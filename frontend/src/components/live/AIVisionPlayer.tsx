import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, HeartPulse, Video } from 'lucide-react';
import { cn } from '@/lib/utils';
import { stream, type Zone } from '@/lib/api';
import { LiveEngine, type HudStats, type TimelineTick } from '@/lib/live/engine';
import {
  LiveConnection,
  TicketUnavailableError,
  type ConnectionStatus,
} from '@/lib/live/liveConnection';
import { frameJpeg, type LiveModeName, type PatternLayer } from '@/lib/live/protocol';
import { effectiveMode, renderOverlay, type DrawnBox, type OverlayState } from '@/lib/live/renderer';
import { hitTest, type RibbonBucket } from '@/lib/live/overlayMath';
import { BAND_LABELS, LIVE_COPY } from '@/lib/live/copy';
import LiveHUD, { type HudGpuTelemetry, type HudToggles } from './LiveHUD';
import PatternOverlayHUD from './PatternOverlayHUD';
import ProvenanceSealBadge, { type ProvenanceSealInfo } from './ProvenanceSealBadge';
import TimelineRibbon from './TimelineRibbon';
import { useLiveLink, type WatchedTrack } from './liveLinkContext';

type Decoded = (ImageBitmap | HTMLImageElement) & { close?: () => void };

const EMPTY_STATS: HudStats = {
  videoFps: 0, rxFps: 0, aiFps: null, gpuMs: null, gpuHistory: [], tracked: 0, jitterMs: 0,
  facesKnown: null, facesNew: null,
};
const MAX_DECODES_IN_FLIGHT = 3;

interface HoverCard {
  id: number;
  cls: string;
  score: number;
  predicted: boolean;
  left: number;
  top: number;
}
const UI_REFRESH_MS = 500;

async function defaultTicket(cameraId: number, purpose: 'live' | 'whep' = 'live'): Promise<string> {
  try {
    const { data } = await stream.getTicket(cameraId, purpose);
    return data.ticket;
  } catch (error) {
    const status = (error as { response?: { status?: number } })?.response?.status ?? 0;
    throw new TicketUnavailableError(status);
  }
}

async function decodeJpeg(blob: Blob): Promise<Decoded> {
  if (typeof createImageBitmap === 'function') return createImageBitmap(blob);
  const url = URL.createObjectURL(blob);
  const image: HTMLImageElement & { close?: () => void } = new Image();
  image.src = url;
  await image.decode();
  image.close = () => URL.revokeObjectURL(url);
  return image;
}

const STATUS_TEXT: Partial<Record<ConnectionStatus, string>> = {
  connecting: LIVE_COPY.connecting,
  reconnecting: LIVE_COPY.reconnecting,
  unavailable: LIVE_COPY.unavailable,
  limit: LIVE_COPY.limit,
  forbidden: LIVE_COPY.forbidden,
  not_found: LIVE_COPY.notFound,
};

export interface AIVisionPlayerProps {
  cameraId: number;
  cameraName: string;
  zones: Zone[];
  mode: LiveModeName;
  allowedModes: LiveModeName[];
  onModeChange?: (mode: LiveModeName) => void;
  toggles: HudToggles;
  onToggle: (key: keyof HudToggles) => void;
  reducedMotion: boolean;
  compact?: boolean;
  className?: string;
  onStatusChange?: (status: ConnectionStatus) => void;
  provenance?: ProvenanceSealInfo | null;
  gpuTelemetry?: HudGpuTelemetry;
  /** Test seams. */
  getTicket?: (cameraId: number, purpose?: 'live' | 'whep') => Promise<string>;
  createSocket?: (url: string) => WebSocket;
  decode?: (blob: Blob) => Promise<Decoded>;
  whepEnabled?: boolean;
}

/**
 * AI Vision live player: WebSocket video drawn on one canvas with the
 * perception overlay for exactly the frame on screen.
 */
export default function AIVisionPlayer({
  cameraId,
  cameraName,
  zones,
  mode,
  allowedModes,
  onModeChange,
  toggles,
  onToggle,
  reducedMotion,
  compact = false,
  className,
  onStatusChange,
  provenance = null,
  gpuTelemetry,
  getTicket = defaultTicket,
  createSocket,
  decode = decodeJpeg,
  whepEnabled = false,
}: AIVisionPlayerProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const ctxRef = useRef<CanvasRenderingContext2D | null | undefined>(undefined);
  const engineRef = useRef(new LiveEngine<Decoded>());
  const connectionRef = useRef<LiveConnection | null>(null);
  const drawnRef = useRef<DrawnBox[]>([]);
  const sizeRef = useRef({ width: 0, height: 0, dpr: 1 });
  const overlayStateRef = useRef<OverlayState | null>(null);
  const inFlightRef = useRef(0);
  const link = useLiveLink();
  const [status, setStatus] = useState<ConnectionStatus>('connecting');
  const [stats, setStats] = useState<HudStats>(EMPTY_STATS);
  const [stale, setStale] = useState(false);
  const [relayDown, setRelayDown] = useState(false);
  const [hasVideo, setHasVideo] = useState(false);
  const [banner, setBanner] = useState<{ text: string; severity: string; type?: string } | null>(null);
  const [patternLayer, setPatternLayer] = useState<PatternLayer | null>(null);
  const [ribbon, setRibbon] = useState<{ buckets: RibbonBucket[]; ticks: TimelineTick[]; now: number }>(() => ({
    buckets: [], ticks: [], now: Date.now() / 1000,
  }));
  const [hovered, setHovered] = useState<HoverCard | null>(null);
  const shownMode = effectiveMode(mode, reducedMotion);

  const latest = useRef({ mode, reducedMotion, toggles, zones, highlight: link?.hoveredTrack ?? null });
  useEffect(() => {
    latest.current = { mode, reducedMotion, toggles, zones, highlight: link?.hoveredTrack ?? null };
  }, [mode, reducedMotion, toggles, zones, link?.hoveredTrack]);

  const onStatusRef = useRef(onStatusChange);
  useEffect(() => {
    onStatusRef.current = onStatusChange;
  }, [onStatusChange]);

  // Socket lifecycle.
  useEffect(() => {
    const engine = engineRef.current;
    const connection = new LiveConnection(
      cameraId,
      {
        onFrame: (header, data) => {
          if (inFlightRef.current >= MAX_DECODES_IN_FLIGHT) return;
          inFlightRef.current += 1;
          const arrival = performance.now();
          decode(frameJpeg(data))
            .then((image) => {
              const width = 'naturalWidth' in image ? image.naturalWidth : image.width;
              const height = 'naturalHeight' in image ? image.naturalHeight : image.height;
              engine.addFrame(header.seq, header.ts, image, width, height, arrival);
            })
            .catch(() => undefined)
            .finally(() => {
              inFlightRef.current -= 1;
            });
        },
        onPacket: (packet) => engine.addPacket(packet, performance.now()),
        onStatus: (next) => {
          setStatus(next);
          onStatusRef.current?.(next);
        },
        receiveRate: () => engine.receiveRate(performance.now()),
      },
      { getTicket: (id) => getTicket(id, 'live'), createSocket },
    );
    connectionRef.current = connection;
    connection.start();

    let whepPc: RTCPeerConnection | null = null;
    if (whepEnabled && typeof RTCPeerConnection !== 'undefined') {
      void getTicket(cameraId, 'whep')
        .then(async (whepTicket) => {
          whepPc = new RTCPeerConnection();
          whepPc.addTransceiver('video', { direction: 'recvonly' });
          const offer = await whepPc.createOffer();
          await whepPc.setLocalDescription(offer);
          const res = await fetch(`/whep/cam_${cameraId}/whep?ticket=${encodeURIComponent(whepTicket)}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/sdp' },
            body: offer.sdp ?? '',
          });
          if (!res.ok) throw new Error(`WHEP HTTP ${res.status}`);
          await whepPc.setRemoteDescription({ type: 'answer', sdp: await res.text() });
        })
        .catch(() => {
          whepPc?.close();
          whepPc = null;
        });
    }

    return () => {
      whepPc?.close();
      connection.stop();
      connectionRef.current = null;
      engine.reset();
    };
  }, [cameraId, getTicket, createSocket, decode, whepEnabled]);

  useEffect(() => {
    connectionRef.current?.setMode(shownMode);
  }, [shownMode]);

  // Canvas sizing.
  useEffect(() => {
    const container = containerRef.current;
    if (!container || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(([entry]) => {
      const dpr = window.devicePixelRatio || 1;
      const { width, height } = entry.contentRect;
      sizeRef.current = { width, height, dpr };
      const canvas = canvasRef.current;
      if (canvas) {
        canvas.width = Math.max(1, Math.round(width * dpr));
        canvas.height = Math.max(1, Math.round(height * dpr));
      }
    });
    observer.observe(container);
    return () => observer.disconnect();
  }, []);

  // Render loop (display rate) and UI refresh (2 Hz).
  useEffect(() => {
    const engine = engineRef.current;
    overlayStateRef.current = {
      shockwaves: new Map(),
      firstSeen: (id, now) => engine.firstSeenAt(id, now),
      trail: (id) => engine.trail(id),
      consumeShockwave: (event) => engine.consumeShockwave(event),
    };
    let raf = 0;
    let lastUi = 0;
    const tick = () => {
      const now = performance.now();
      const snapshot = engine.snapshot(now);
      const canvas = canvasRef.current;
      if (canvas && ctxRef.current === undefined) {
        // Resolve once: environments without canvas support return null.
        ctxRef.current = canvas.getContext('2d');
      }
      const ctx = ctxRef.current ?? null;
      const { width, height, dpr } = sizeRef.current;
      if (ctx && width > 0 && height > 0 && overlayStateRef.current) {
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        const current = latest.current;
        drawnRef.current = renderOverlay(
          ctx,
          snapshot,
          {
            mode: current.mode,
            reducedMotion: current.reducedMotion,
            toggles: current.toggles,
            highlightTrack: current.highlight,
            zones: current.zones,
            now,
            width,
            height,
          },
          overlayStateRef.current,
        );
      }
      if (now - lastUi >= UI_REFRESH_MS) {
        lastUi = now;
        setStats(engine.stats());
        setStale(snapshot.stale);
        setRelayDown(snapshot.relayDown);
        setHasVideo(snapshot.frame !== null);
        const alert = snapshot.alerts[snapshot.alerts.length - 1];
        setBanner(alert ? { text: alert.text, severity: alert.severity, type: alert.type } : null);
        setPatternLayer(snapshot.pattern ?? null);
        setRibbon({ buckets: [...engine.ribbon], ticks: [...engine.ticks], now: Date.now() / 1000 });
        if (link) {
          const zoneNames = new Map(latest.current.zones.map((z) => [z.id, z.name]));
          const effective = effectiveMode(latest.current.mode, latest.current.reducedMotion);
          const watched: WatchedTrack[] = snapshot.tracks.map((track) => {
            const face = snapshot.faces.get(track.id);
            let identity: string | null = null;
            let note: string | null = null;
            if (face && (face.status === 'known' || face.status === 'new' || face.status === 'enrolled')) {
              identity = effective === 'cinematic'
                ? (face.status === 'known' ? LIVE_COPY.knownPerson : 'New')
                : face.label ?? (face.status === 'known' ? 'Known' : 'New');
              note = [
                face.band && face.status === 'known' ? BAND_LABELS[face.band] : null,
                face.samples ? `${face.samples} ${LIVE_COPY.agree}` : null,
                face.provisional ? LIVE_COPY.autoEnrolled : null,
                effective !== 'cinematic' && face.seenToday ? `seen ${face.seenToday}× today` : null,
              ].filter(Boolean).join(' · ') || null;
            }
            return {
              id: track.id,
              cls: track.cls,
              dwell: track.age,
              zones: track.zones.map((id) => zoneNames.get(id) ?? `zone ${id}`),
              identity,
              identityNote: note,
              predicted: track.predicted,
            };
          });
          link.setWatching(watched);
        }
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
    // `link.setWatching` is stable (state setter); the context object changes on every hover.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [link?.setWatching]);

  const onMouseMove = useCallback(
    (event: React.MouseEvent<HTMLCanvasElement>) => {
      const rect = event.currentTarget.getBoundingClientRect();
      const x = event.clientX - rect.left;
      const y = event.clientY - rect.top;
      const id = hitTest(drawnRef.current, x, y);
      link?.setHoveredTrack(id);
      const track = id === null ? null : engineRef.current.tracks().find((t) => t.id === id) ?? null;
      setHovered(
        track
          ? {
              id: track.id,
              cls: track.cls,
              score: track.score,
              predicted: track.predicted,
              left: Math.min(x + 12, Math.max(0, rect.width - 160)),
              top: y + 12,
            }
          : null,
      );
    },
    [link],
  );

  const statusText = status === 'live' ? (hasVideo ? null : LIVE_COPY.waitingVideo) : STATUS_TEXT[status] ?? null;
  const live = status === 'live' && hasVideo;

  return (
    <div className={cn('flex flex-col', className)}>
      <div ref={containerRef} className="relative aspect-video w-full overflow-hidden bg-slate-900">
        <canvas
          ref={canvasRef}
          className="absolute inset-0 h-full w-full"
          role="img"
          aria-label={`${cameraName} live view with AI overlay`}
          onMouseMove={onMouseMove}
          onMouseLeave={() => {
            link?.setHoveredTrack(null);
            setHovered(null);
          }}
        />
        {statusText && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 text-center text-sm text-slate-300" role="status">
            {status !== 'live' && status !== 'connecting' && <Video className="h-7 w-7 text-slate-500" aria-hidden />}
            <span>{statusText}</span>
          </div>
        )}
        {(toggles.hud || !compact) && (
          <LiveHUD
            stats={stats}
            mode={mode}
            allowedModes={allowedModes}
            onModeChange={(next) => onModeChange?.(next)}
            toggles={toggles}
            onToggle={onToggle}
            reducedMotion={reducedMotion}
            live={live}
            stale={stale}
            compact={compact}
            gpuTelemetry={gpuTelemetry}
          />
        )}
        {(toggles.patterns ?? true) && (
          <PatternOverlayHUD pattern={patternLayer} stale={stale} compact={compact} />
        )}
        {(toggles.hud || !compact) && provenance && (
          <ProvenanceSealBadge
            provenance={provenance}
            stale={stale}
            compact={compact}
            elevated={Boolean(banner)}
          />
        )}
        {relayDown && (
          <div className="absolute right-2 top-2 z-10 rounded-md border border-amber-400/50 bg-slate-950/90 px-2.5 py-1 text-[11px] font-semibold text-amber-200" role="status">
            {LIVE_COPY.relayDown}
          </div>
        )}
        {live && stale && (
          <div className="absolute inset-x-0 top-1/2 z-10 mx-auto w-fit -translate-y-1/2 rounded-md border border-amber-400/40 bg-slate-950/85 px-3 py-1.5 text-xs font-semibold tracking-wide text-amber-200" role="status">
            {LIVE_COPY.aiPaused}
          </div>
        )}
        {banner && (
          <div
            className={cn(
              'absolute inset-x-2 bottom-2 z-10 flex items-center gap-2 rounded-md border px-3 py-1.5 text-xs font-semibold',
              banner.type === 'pattern:person_down'
                ? 'border-teal-400/60 bg-teal-950/85 text-teal-100'
                : banner.severity === 'critical'
                  ? 'border-red-500/60 bg-red-950/85 text-red-100'
                  : 'border-amber-500/50 bg-slate-950/85 text-amber-100',
            )}
            role="alert"
          >
            {banner.type === 'pattern:person_down' ? (
              <HeartPulse className="h-3.5 w-3.5 shrink-0 text-teal-300" aria-hidden />
            ) : (
              <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden />
            )}
            <span className="truncate">{banner.text}</span>
            <Link to={`/alerts?camera_id=${cameraId}`} className="ml-auto whitespace-nowrap underline-offset-2 hover:underline">
              {LIVE_COPY.alertOpen}
            </Link>
          </div>
        )}
        {hovered && !compact && (
          <div
            className="pointer-events-none absolute z-20 rounded-md border border-white/10 bg-slate-950/90 px-2 py-1 font-mono text-[10px] text-slate-200"
            style={{ left: hovered.left, top: hovered.top }}
          >
            <div>{hovered.cls.toUpperCase()}{shownMode !== 'cinematic' && ` #${hovered.id}`}</div>
            {shownMode === 'analyst' && (
              <div title={LIVE_COPY.confidenceTooltip} aria-label={LIVE_COPY.confidenceTooltip}>
                {LIVE_COPY.confidenceTooltip}: {hovered.score.toFixed(2)}
              </div>
            )}
            {hovered.predicted && <div className="text-slate-400">{LIVE_COPY.predicted}</div>}
          </div>
        )}
      </div>
      {!compact && shownMode !== 'cinematic' && (
        <TimelineRibbon buckets={ribbon.buckets} ticks={ribbon.ticks} now={ribbon.now} showCounts />
      )}
    </div>
  );
}
