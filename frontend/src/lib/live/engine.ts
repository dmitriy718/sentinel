/**
 * Client-side state for one AI Vision live view: jitter buffer, packets,
 * face results, alert events, timeline ribbon and HUD statistics.
 *
 * DOM-free so it can be unit-tested; the player feeds it frames and packets
 * and asks for a render snapshot every animation frame.
 */
import {
  addRibbonSample,
  isAiStale,
  jitterDelayMs,
  packetIntervalMs,
  resolveTracks,
  type ResolvedTrack,
  type RibbonBucket,
} from './overlayMath';
import type {
  AlertEventPacket,
  EnrollEventPacket,
  FacePacket,
  LivePacket,
  PatternLayer,
  PerceptionPacket,
  StatusPacket,
} from './protocol';

export interface DrawableImage {
  close?: () => void;
}

export interface FrameEntry<I extends DrawableImage = DrawableImage> {
  seq: number;
  ts: number;
  arrival: number;
  image: I;
  width: number;
  height: number;
}

export interface FaceInfo {
  trackId: number;
  status: FacePacket['st'];
  label: string | null;
  band: FacePacket['band'];
  samples: string | null;
  provisional: boolean;
  seenToday: number | null;
  faceBox: FacePacket['fb'];
  receivedAt: number;
}

export interface AlertInfo {
  event: string;
  trackId: number | null;
  severity: AlertEventPacket['sev'];
  text: string;
  type: string;
  flood: boolean;
  receivedAt: number;
}

export interface TimelineTick {
  ts: number;
  kind: 'alert' | 'enroll';
}

export interface HudStats {
  videoFps: number;
  rxFps: number;
  aiFps: number | null;
  gpuMs: number | null;
  gpuHistory: number[];
  tracked: number;
  jitterMs: number;
  facesKnown: number | null;
  facesNew: number | null;
}

export interface RenderSnapshot<I extends DrawableImage = DrawableImage> {
  frame: FrameEntry<I> | null;
  packetW: number;
  packetH: number;
  tracks: ResolvedTrack[];
  faces: Map<number, FaceInfo>;
  occupiedZones: Set<number>;
  stale: boolean;
  facesStale: boolean;
  relayDown: boolean;
  alerts: AlertInfo[];
  pattern?: PatternLayer | null;
}

const MAX_FRAMES = 12;
const MAX_PACKETS = 48;
const PACKET_HISTORY_S = 4;
const MAX_LATENCY_SAMPLES = 90;
const ALERT_TTL_MS = 8000;
const FACE_TTL_MS = 10000;
const TRAIL_SECONDS = 3;

export class LiveEngine<I extends DrawableImage = DrawableImage> {
  private frames: FrameEntry<I>[] = [];
  private current: FrameEntry<I> | null = null;
  private packets: PerceptionPacket[] = [];
  private frameArrivals = new Map<number, number>();
  private latencySamples: number[] = [];
  private faces = new Map<number, FaceInfo>();
  private alerts: AlertInfo[] = [];
  private firedShockwaves = new Set<string>();
  private trails = new Map<number, Array<{ x: number; y: number; ts: number }>>();
  private firstSeen = new Map<number, number>();
  private receivedTimes: number[] = [];
  private displayedTimes: number[] = [];
  private gpuHistory: number[] = [];
  private lastPacketArrival: number | null = null;
  private lastTracks: ResolvedTrack[] = [];
  private facesStatus: StatusPacket = { t: 's' };
  ribbon: RibbonBucket[] = [];
  ticks: TimelineTick[] = [];
  relayDown = false;
  detectorStale = false;
  facesStale = false;

  addFrame(seq: number, ts: number, image: I, width: number, height: number, arrival: number): void {
    const entry: FrameEntry<I> = { seq, ts, arrival, image, width, height };
    this.frames.push(entry);
    this.frames.sort((a, b) => a.seq - b.seq);
    while (this.frames.length > MAX_FRAMES) {
      const dropped = this.frames.shift();
      if (dropped && dropped !== this.current) dropped.image.close?.();
    }
    this.frameArrivals.set(seq, arrival);
    if (this.frameArrivals.size > 256) {
      const oldest = this.frameArrivals.keys().next().value;
      if (oldest !== undefined) this.frameArrivals.delete(oldest);
    }
    this.receivedTimes.push(arrival);
    this.receivedTimes = this.receivedTimes.filter((t) => arrival - t <= 2000);
  }

  addPacket(packet: LivePacket, arrival: number): void {
    switch (packet.t) {
      case 'p':
        this.addPerception(packet, arrival);
        break;
      case 'f':
        this.addFace(packet, arrival);
        break;
      case 'e':
        this.addEvent(packet, arrival);
        break;
      case 's':
        if (packet.relay) this.relayDown = packet.relay === 'down';
        if (packet.detector) this.detectorStale = packet.detector === 'stale';
        if (packet.faces) this.facesStale = packet.faces === 'stale';
        if (packet.faces_known !== undefined || packet.faces_new !== undefined) {
          this.facesStatus = { ...this.facesStatus, ...packet };
        }
        break;
      default:
        break;
    }
  }

  private addPerception(packet: PerceptionPacket, arrival: number): void {
    if (packet.ts === null) return;
    this.detectorStale = false;
    this.lastPacketArrival = arrival;
    this.packets.push(packet);
    this.packets.sort((a, b) => (a.ts ?? 0) - (b.ts ?? 0));
    const newest = this.packets[this.packets.length - 1].ts ?? packet.ts;
    this.packets = this.packets.filter((p) => (p.ts ?? 0) >= newest - PACKET_HISTORY_S).slice(-MAX_PACKETS);
    if (packet.seq !== null) {
      const frameArrival = this.frameArrivals.get(packet.seq);
      if (frameArrival !== undefined) {
        this.latencySamples.push(arrival - frameArrival);
        if (this.latencySamples.length > MAX_LATENCY_SAMPLES) this.latencySamples.shift();
      }
    }
    if (packet.ms !== null) {
      this.gpuHistory.push(packet.ms);
      if (this.gpuHistory.length > 60) this.gpuHistory.shift();
    }
    const people = packet.objs.filter((o) => o.c === 'person').length;
    this.ribbon = addRibbonSample(this.ribbon, packet.ts, people);
  }

  private addFace(packet: FacePacket, arrival: number): void {
    if (packet.id === null) return;
    this.faces.set(packet.id, {
      trackId: packet.id,
      status: packet.st,
      label: packet.label,
      band: packet.band,
      samples: packet.n,
      provisional: packet.provisional,
      seenToday: typeof packet.seen_today === 'number' ? packet.seen_today : null,
      faceBox: packet.fb,
      receivedAt: arrival,
    });
  }

  private addEvent(packet: AlertEventPacket | EnrollEventPacket, arrival: number): void {
    const ts = packet.ts ?? arrival / 1000;
    if (packet.kind === 'alert') {
      this.alerts.push({
        event: packet.event,
        trackId: packet.id,
        severity: packet.sev,
        text: packet.text,
        type: packet.type,
        flood: packet.flood,
        receivedAt: arrival,
      });
      this.alerts = this.alerts.slice(-10);
      this.ticks.push({ ts, kind: 'alert' });
    } else {
      this.ticks.push({ ts, kind: 'enroll' });
    }
    this.ticks = this.ticks.filter((t) => t.ts > ts - 300).slice(-200);
  }

  get packetIntervalMs(): number {
    return packetIntervalMs(this.packets);
  }

  get jitterMs(): number {
    return jitterDelayMs(this.latencySamples);
  }

  isStale(now: number): boolean {
    return this.detectorStale || isAiStale(now, this.lastPacketArrival, this.packetIntervalMs);
  }

  /** Pick the newest frame whose jitter-buffer delay has elapsed. */
  selectFrame(now: number): FrameEntry<I> | null {
    const delay = this.jitterMs;
    let chosen: FrameEntry<I> | null = null;
    for (const frame of this.frames) {
      if (frame.arrival + delay <= now) chosen = frame;
    }
    if (chosen && chosen !== this.current) {
      const pick = chosen;
      for (const frame of this.frames) {
        if (frame.seq < pick.seq && frame !== this.current) frame.image.close?.();
      }
      this.frames = this.frames.filter((f) => f.seq >= pick.seq);
      this.current?.image.close?.();
      this.current = pick;
      this.displayedTimes.push(now);
    }
    this.displayedTimes = this.displayedTimes.filter((t) => now - t <= 2000);
    return this.current;
  }

  /** First time a track was drawn (for the lock-on animation). */
  firstSeenAt(trackId: number, now: number): number {
    const seen = this.firstSeen.get(trackId);
    if (seen !== undefined) return seen;
    this.firstSeen.set(trackId, now);
    return now;
  }

  trail(trackId: number): Array<{ x: number; y: number; ts: number }> {
    return this.trails.get(trackId) ?? [];
  }

  /** Fire the critical-alert shockwave once per alert event. */
  consumeShockwave(eventId: string): boolean {
    if (this.firedShockwaves.has(eventId)) return false;
    this.firedShockwaves.add(eventId);
    if (this.firedShockwaves.size > 200) {
      const first = this.firedShockwaves.values().next().value;
      if (first !== undefined) this.firedShockwaves.delete(first);
    }
    return true;
  }

  snapshot(now: number): RenderSnapshot<I> {
    const frame = this.selectFrame(now);
    const stale = this.isStale(now);
    const latest = this.packets[this.packets.length - 1];
    const packetW = latest?.w ?? frame?.width ?? 1;
    const packetH = latest?.h ?? frame?.height ?? 1;
    const t = frame?.ts ?? latest?.ts ?? 0;
    const tracks = frame || latest
      ? resolveTracks(this.packets, t, { packetIntervalMs: this.packetIntervalMs, stale })
      : [];
    this.lastTracks = tracks;
    const active = new Set(tracks.map((track) => track.id));
    for (const track of tracks) {
      const cx = (track.box[0] + track.box[2]) / 2;
      const cy = (track.box[1] + track.box[3]) / 2;
      const points = this.trails.get(track.id) ?? [];
      const last = points[points.length - 1];
      if (!last || last.ts < t) points.push({ x: cx, y: cy, ts: t });
      this.trails.set(track.id, points.filter((p) => t - p.ts <= TRAIL_SECONDS));
    }
    for (const id of [...this.trails.keys()]) if (!active.has(id)) this.trails.delete(id);
    for (const id of [...this.firstSeen.keys()]) if (!active.has(id)) this.firstSeen.delete(id);
    for (const [id, face] of this.faces) if (now - face.receivedAt > FACE_TTL_MS) this.faces.delete(id);
    this.alerts = this.alerts.filter((a) => now - a.receivedAt <= ALERT_TTL_MS);
    const occupiedZones = new Set<number>();
    for (const track of tracks) for (const zone of track.zones) occupiedZones.add(zone);
    let activePacket: PerceptionPacket | null = null;
    for (const pkt of this.packets) {
      if (pkt.ts !== null && pkt.ts <= t) {
        if (!activePacket || (activePacket.ts ?? -Infinity) <= pkt.ts) activePacket = pkt;
      }
    }
    if (!activePacket) activePacket = latest ?? null;
    let pattern: PatternLayer | null = null;
    if (activePacket?.pt) {
      const ageS = activePacket.ts !== null ? Math.max(0, t - activePacket.ts) : 0;
      if (ageS <= 0.55) {
        pattern = activePacket.pt;
      } else if (activePacket.pt.inactive.length > 0 || activePacket.pt.sh) {
        pattern = {
          sk: [],
          inactive: activePacket.pt.inactive,
          ...(activePacket.pt.sh ? { sh: true } : {}),
        };
      }
    }
    return {
      frame,
      packetW,
      packetH,
      tracks,
      faces: this.faces,
      occupiedZones,
      stale,
      facesStale: this.facesStale,
      relayDown: this.relayDown,
      alerts: this.alerts,
      pattern,
    };
  }

  stats(): HudStats {
    const latest = this.packets[this.packets.length - 1];
    return {
      videoFps: this.displayedTimes.length / 2,
      rxFps: this.receivedTimes.length / 2,
      aiFps: latest?.fps ?? null,
      gpuMs: latest?.ms ?? null,
      gpuHistory: [...this.gpuHistory],
      tracked: this.lastTracks.length,
      jitterMs: this.jitterMs,
      facesKnown: this.facesStatus.faces_known ?? null,
      facesNew: this.facesStatus.faces_new ?? null,
    };
  }

  /** Frames received per second over the last 2 s (reported to the relay). */
  receiveRate(now: number): number {
    this.receivedTimes = this.receivedTimes.filter((t) => now - t <= 2000);
    return this.receivedTimes.length / 2;
  }

  tracks(): ResolvedTrack[] {
    return this.lastTracks;
  }

  reset(): void {
    for (const frame of this.frames) frame.image.close?.();
    this.current?.image.close?.();
    this.frames = [];
    this.current = null;
    this.packets = [];
    this.lastPacketArrival = null;
    this.relayDown = false;
    this.detectorStale = false;
    this.facesStale = false;
    this.faces.clear();
    this.trails.clear();
    this.firstSeen.clear();
  }
}
