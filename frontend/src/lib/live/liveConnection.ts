/**
 * WebSocket connection manager for one AI Vision live view.
 *
 * Fetches a single-use `live` ticket for every socket, reconnects with
 * backoff, rolls over to a fresh socket before the server-side session ends
 * (no visible gap), reports the receive rate for adaptive quality, and keeps
 * the server informed of the overlay mode.
 */
import { CLOSE, parseFrameHeader, parsePacket, type FrameHeader, type LiveModeName, type LivePacket } from './protocol';

export type ConnectionStatus =
  | 'connecting'
  | 'live'
  | 'reconnecting'
  | 'unavailable'
  | 'limit'
  | 'forbidden'
  | 'not_found';

export interface LiveConnectionHandlers {
  onFrame: (header: FrameHeader, data: ArrayBuffer) => void;
  onPacket: (packet: LivePacket) => void;
  onStatus: (status: ConnectionStatus) => void;
  receiveRate: () => number;
}

export interface LiveConnectionDeps {
  getTicket: (cameraId: number) => Promise<string>;
  createSocket?: (url: string) => WebSocket;
  location?: { protocol: string; host: string };
}

export class TicketUnavailableError extends Error {
  readonly status: number;

  constructor(status: number) {
    super(`ticket unavailable (${status})`);
    this.status = status;
  }
}

const REPORT_INTERVAL_MS = 2000;
const ROLLOVER_FALLBACK_MS = 3000;

export function liveSocketUrl(cameraId: number, ticket: string, location: { protocol: string; host: string }): string {
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  return `${scheme}://${location.host}/ws/live/${cameraId}?ticket=${encodeURIComponent(ticket)}`;
}

/** Retry delay (ms) after a close code; null means do not retry automatically. */
export function retryDelayForClose(code: number, attempt: number): { delay: number; status: ConnectionStatus } {
  const backoff = Math.min(15000, 500 * 2 ** Math.min(attempt, 5));
  switch (code) {
    case CLOSE.SESSION_ENDED:
      return { delay: 0, status: 'reconnecting' };
    case CLOSE.LIMIT:
      return { delay: 15000, status: 'limit' };
    case CLOSE.UNAVAILABLE:
      return { delay: Math.max(2000, backoff), status: 'unavailable' };
    case CLOSE.FORBIDDEN:
      return { delay: 30000, status: 'forbidden' };
    case CLOSE.NOT_FOUND:
      return { delay: 30000, status: 'not_found' };
    case CLOSE.UNAUTHORIZED:
      return { delay: attempt === 0 ? 0 : backoff, status: 'reconnecting' };
    default:
      return { delay: backoff, status: 'reconnecting' };
  }
}

export class LiveConnection {
  private socket: WebSocket | null = null;
  private pending: WebSocket | null = null;
  private stopped = false;
  private attempt = 0;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private reportTimer: ReturnType<typeof setInterval> | null = null;
  private rolloverTimer: ReturnType<typeof setTimeout> | null = null;
  private mode: LiveModeName = 'guard';
  private promotePending: (() => void) | null = null;
  private readonly createSocket: (url: string) => WebSocket;
  private readonly location: { protocol: string; host: string };

  private readonly cameraId: number;
  private readonly handlers: LiveConnectionHandlers;
  private readonly deps: LiveConnectionDeps;

  constructor(cameraId: number, handlers: LiveConnectionHandlers, deps: LiveConnectionDeps) {
    this.cameraId = cameraId;
    this.handlers = handlers;
    this.deps = deps;
    this.createSocket = deps.createSocket ?? ((url) => new WebSocket(url));
    this.location = deps.location ?? window.location;
  }

  start(): void {
    this.stopped = false;
    void this.open(false);
    this.reportTimer = setInterval(() => this.report(), REPORT_INTERVAL_MS);
  }

  stop(): void {
    this.stopped = true;
    if (this.retryTimer) clearTimeout(this.retryTimer);
    if (this.reportTimer) clearInterval(this.reportTimer);
    if (this.rolloverTimer) clearTimeout(this.rolloverTimer);
    for (const socket of [this.socket, this.pending]) {
      if (socket && socket.readyState <= 1) socket.close(1000, 'viewer closed');
    }
    this.socket = null;
    this.pending = null;
  }

  setMode(mode: LiveModeName): void {
    this.mode = mode;
    this.send(this.socket, { t: 'mode', mode });
  }

  private send(socket: WebSocket | null, payload: object): void {
    if (socket && socket.readyState === 1) socket.send(JSON.stringify(payload));
  }

  private report(): void {
    this.send(this.socket, { t: 'rx', fps: Math.round(this.handlers.receiveRate() * 10) / 10 });
  }

  private scheduleRetry(code: number): void {
    if (this.stopped) return;
    const { delay, status } = retryDelayForClose(code, this.attempt);
    this.attempt += 1;
    this.handlers.onStatus(status);
    if (this.retryTimer) clearTimeout(this.retryTimer);
    this.retryTimer = setTimeout(() => void this.open(false), delay);
  }

  private async open(rollover: boolean): Promise<void> {
    if (this.stopped) return;
    if (!rollover) this.handlers.onStatus(this.attempt === 0 ? 'connecting' : 'reconnecting');
    let ticket: string;
    try {
      ticket = await this.deps.getTicket(this.cameraId);
    } catch (error) {
      if (rollover) return; // the current socket keeps running until it ends
      const status = error instanceof TicketUnavailableError ? error.status : 0;
      this.scheduleRetry(status === 503 ? CLOSE.UNAVAILABLE : status === 404 ? CLOSE.NOT_FOUND : 1006);
      return;
    }
    if (this.stopped) return;
    const socket = this.createSocket(liveSocketUrl(this.cameraId, ticket, this.location));
    socket.binaryType = 'arraybuffer';
    if (rollover) this.pending = socket;
    else this.socket = socket;
    let promoted = !rollover;

    const promote = () => {
      if (promoted || this.stopped) return;
      promoted = true;
      const old = this.socket;
      this.socket = socket;
      this.pending = null;
      this.promotePending = null;
      if (this.rolloverTimer) clearTimeout(this.rolloverTimer);
      if (old && old.readyState <= 1) old.close(1000, 'rolled over');
    };
    if (rollover) this.promotePending = promote;

    socket.onmessage = (event: MessageEvent) => {
      if (this.stopped) return;
      if (event.data instanceof ArrayBuffer) {
        promote();
        if (socket !== this.socket) return;
        const header = parseFrameHeader(event.data);
        if (header) this.handlers.onFrame(header, event.data);
        return;
      }
      if (typeof event.data !== 'string') return;
      const packet = parsePacket(event.data);
      if (!packet) return;
      if (packet.t === 'hello') {
        this.attempt = 0;
        this.send(socket, { t: 'mode', mode: this.mode });
        if (!promoted) {
          this.rolloverTimer = setTimeout(promote, ROLLOVER_FALLBACK_MS);
          return;
        }
        this.handlers.onStatus('live');
      }
      if (socket !== this.socket) return;
      if (packet.t === 's' && packet.expires_in !== undefined) {
        if (!this.pending) void this.open(true);
        return;
      }
      this.handlers.onPacket(packet);
    };

    socket.onclose = (event: CloseEvent) => {
      if (this.stopped) return;
      if (socket === this.pending) {
        this.pending = null;
        return;
      }
      if (socket !== this.socket) return; // an old socket after rollover
      this.socket = null;
      if (this.pending && this.promotePending) {
        this.promotePending();
        return;
      }
      this.scheduleRetry(event.code);
    };
  }
}
