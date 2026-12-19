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
import {
  buildTrickleIceSdpFrag,
  buildWhepUrl,
  DEFAULT_ICE_GATHER_TIMEOUT_MS,
  DEFAULT_WHEP_TIMEOUT_MS,
  normalizeIceServers,
  resolveWhepLocation,
  type LiveTransportMode,
} from '@/lib/live/whep';
import { hitTest, type RibbonBucket } from '@/lib/live/overlayMath';
import { BAND_LABELS, LIVE_COPY } from '@/lib/live/copy';
import LiveHUD, { type HudGpuTelemetry, type HudToggles } from './LiveHUD';
import PatternOverlayHUD from './PatternOverlayHUD';
import ProvenanceSealBadge, { type ProvenanceSealInfo } from './ProvenanceSealBadge';
import TimelineRibbon from './TimelineRibbon';
import { useLiveLink, type WatchedTrack } from './liveLinkContext';

type Decoded = (ImageBitmap | HTMLImageElement) & { close?: () => void };
type VideoWithFrameCallback = HTMLVideoElement & {
  requestVideoFrameCallback?: (callback: () => void) => number;
  cancelVideoFrameCallback?: (handle: number) => void;
};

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
  whepIceServers?: ReadonlyArray<string | RTCIceServer>;
  whepPath?: string | null;
  whepTimeoutMs?: number;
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
  whepIceServers,
  whepPath,
  whepTimeoutMs = DEFAULT_WHEP_TIMEOUT_MS,
}: AIVisionPlayerProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const ctxRef = useRef<CanvasRenderingContext2D | null | undefined>(undefined);
  const engineRef = useRef(new LiveEngine<Decoded>());
  const connectionRef = useRef<LiveConnection | null>(null);
  const drawnRef = useRef<DrawnBox[]>([]);
  const sizeRef = useRef({ width: 0, height: 0, dpr: 1 });
  const overlayStateRef = useRef<OverlayState | null>(null);
  const inFlightRef = useRef(0);
  const whepActiveRef = useRef(false);
  const link = useLiveLink();
  const [status, setStatus] = useState<ConnectionStatus>('connecting');
  const [stats, setStats] = useState<HudStats>(EMPTY_STATS);
  const [stale, setStale] = useState(false);
  const [relayDown, setRelayDown] = useState(false);
  const [hasVideo, setHasVideo] = useState(false);
  const [whepSession, setWhepSession] = useState<{
    cameraId: number;
    active: boolean;
    transport: LiveTransportMode;
  }>({ cameraId, active: false, transport: 'ws' });
  const [banner, setBanner] = useState<{ text: string; severity: string; type?: string } | null>(null);
  const [patternLayer, setPatternLayer] = useState<PatternLayer | null>(null);
  const [ribbon, setRibbon] = useState<{ buckets: RibbonBucket[]; ticks: TimelineTick[]; now: number }>(() => ({
    buckets: [], ticks: [], now: Date.now() / 1000,
  }));
  const [hovered, setHovered] = useState<HoverCard | null>(null);
  const shownMode = effectiveMode(mode, reducedMotion);
  const iceServersKey = JSON.stringify(normalizeIceServers(whepIceServers));
  const whepActive = whepEnabled && whepSession.cameraId === cameraId && whepSession.active;
  const transportMode: LiveTransportMode =
    !whepEnabled || whepSession.cameraId !== cameraId ? 'ws' : whepSession.transport;

  const latest = useRef({ mode, reducedMotion, toggles, zones, highlight: link?.hoveredTrack ?? null });
  useEffect(() => {
    latest.current = { mode, reducedMotion, toggles, zones, highlight: link?.hoveredTrack ?? null };
  }, [mode, reducedMotion, toggles, zones, link?.hoveredTrack]);

  const onStatusRef = useRef(onStatusChange);
  useEffect(() => {
    onStatusRef.current = onStatusChange;
  }, [onStatusChange]);

  // WebSocket lifecycle (video fallback + live AI perception/face/pattern packets).
  useEffect(() => {
    const engine = engineRef.current;
    const connection = new LiveConnection(
      cameraId,
      {
        onFrame: (header, data) => {
          // Once WHEP video has confirmed a decoded frame, suppress WS JPEG decode
          // while keeping JSON AI overlays active over the WebSocket.
          if (whepActiveRef.current) return;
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

    return () => {
      connection.stop();
      connectionRef.current = null;
      engine.reset();
    };
  }, [cameraId, getTicket, createSocket, decode]);

  // Optional WHEP (WebRTC) transport gated on first decoded video frame.
  useEffect(() => {
    whepActiveRef.current = false;
    const video = videoRef.current as VideoWithFrameCallback | null;
    if (!whepEnabled || typeof RTCPeerConnection === 'undefined') {
      if (video && video.srcObject) video.srcObject = null;
      return;
    }

    const iceServers = JSON.parse(iceServersKey) as RTCIceServer[];
    let cancelled = false;
    let fallenBack = false;
    let offerPosted = false;
    let deletedResource = false;
    let pc: RTCPeerConnection | null = null;
    let resourceUrl: string | null = null;
    let etag: string | null = null;
    let offerSdp = '';
    let firstFrameTimer: ReturnType<typeof setTimeout> | null = null;
    let iceGatherTimer: ReturnType<typeof setTimeout> | null = null;
    let resolveGather: (() => void) | null = null;
    let rvfcHandle: number | null = null;
    let onVideoReady: (() => void) | null = null;
    let onVideoError: (() => void) | null = null;
    const pendingTrickleCandidates: RTCIceCandidate[] = [];
    const abortController = new AbortController();

    const finishGather = () => {
      if (iceGatherTimer) {
        clearTimeout(iceGatherTimer);
        iceGatherTimer = null;
      }
      if (resolveGather) {
        const resolve = resolveGather;
        resolveGather = null;
        resolve();
      }
    };

    const detachVideoListeners = () => {
      if (!video) return;
      if (rvfcHandle !== null && typeof video.cancelVideoFrameCallback === 'function') {
        try {
          video.cancelVideoFrameCallback(rvfcHandle);
        } catch {
          // Ignore video callback cancellation errors during teardown
        }
        rvfcHandle = null;
      }
      if (onVideoReady) {
        video.removeEventListener('loadeddata', onVideoReady);
        video.removeEventListener('playing', onVideoReady);
        onVideoReady = null;
      }
      if (onVideoError) {
        video.removeEventListener('error', onVideoError);
        onVideoError = null;
      }
    };

    const teardownWhep = (sendDelete: boolean) => {
      finishGather();
      if (firstFrameTimer) {
        clearTimeout(firstFrameTimer);
        firstFrameTimer = null;
      }
      abortController.abort();
      detachVideoListeners();
      if (video) {
        video.srcObject = null;
      }
      if (pc) {
        pc.ontrack = null;
        pc.onicecandidate = null;
        pc.onicegatheringstatechange = null;
        pc.oniceconnectionstatechange = null;
        pc.onconnectionstatechange = null;
        try {
          pc.close();
        } catch {
          // Ignore close errors on already-closed connections
        }
        pc = null;
      }
      if (sendDelete && resourceUrl && !deletedResource) {
        deletedResource = true;
        const target = resourceUrl;
        void fetch(target, { method: 'DELETE', keepalive: true }).catch(() => undefined);
      }
    };

    const fallbackToWs = () => {
      if (cancelled || fallenBack) return;
      fallenBack = true;
      whepActiveRef.current = false;
      teardownWhep(true);
      setWhepSession({ cameraId, active: false, transport: 'ws_fallback' });
    };

    const confirmDecodedFrame = () => {
      if (cancelled || fallenBack || whepActiveRef.current) return;
      if (firstFrameTimer) {
        clearTimeout(firstFrameTimer);
        firstFrameTimer = null;
      }
      whepActiveRef.current = true;
      setWhepSession({ cameraId, active: true, transport: 'webrtc' });
      setHasVideo(true);
    };

    const sendTrickleCandidate = (candidate: RTCIceCandidate) => {
      if (cancelled || fallenBack || !resourceUrl || !candidate.candidate) return;
      const localSdp = pc?.localDescription?.sdp || offerSdp;
      const headers: Record<string, string> = {
        'Content-Type': 'application/trickle-ice-sdpfrag',
      };
      if (etag) headers['If-Match'] = etag;
      void fetch(resourceUrl, {
        method: 'PATCH',
        headers,
        body: buildTrickleIceSdpFrag(localSdp, candidate),
      }).catch(() => undefined);
    };

    firstFrameTimer = setTimeout(() => {
      fallbackToWs();
    }, whepTimeoutMs);

    void (async () => {
      try {
        const whepTicket = await getTicket(cameraId, 'whep');
        if (cancelled || fallenBack) return;

        pc = new RTCPeerConnection({ iceServers });
        pc.addTransceiver('video', { direction: 'recvonly' });

        const gatherPromise = new Promise<void>((resolve) => {
          resolveGather = resolve;
        });

        pc.onicegatheringstatechange = () => {
          if (pc?.iceGatheringState === 'complete') {
            finishGather();
          }
        };

        pc.onicecandidate = (event) => {
          if (cancelled || fallenBack) return;
          if (!event.candidate) {
            finishGather();
            return;
          }
          if (offerPosted) {
            if (resourceUrl) {
              sendTrickleCandidate(event.candidate);
            } else {
              pendingTrickleCandidates.push(event.candidate);
            }
          }
        };

        pc.oniceconnectionstatechange = () => {
          const state = pc?.iceConnectionState;
          if (state === 'failed' || state === 'disconnected' || state === 'closed') {
            fallbackToWs();
          }
        };

        pc.onconnectionstatechange = () => {
          const state = pc?.connectionState;
          if (state === 'failed' || state === 'closed') {
            fallbackToWs();
          }
        };

        pc.ontrack = (event) => {
          if (cancelled || fallenBack || !video) return;
          detachVideoListeners();
          const streamObj =
            event.streams?.[0] ??
            (typeof MediaStream !== 'undefined' && event.track ? new MediaStream([event.track]) : null);
          video.srcObject = streamObj;

          onVideoError = () => fallbackToWs();
          video.addEventListener('error', onVideoError);

          if (typeof video.requestVideoFrameCallback === 'function') {
            rvfcHandle = video.requestVideoFrameCallback(() => {
              rvfcHandle = null;
              confirmDecodedFrame();
            });
          } else {
            onVideoReady = () => {
              if (video.videoWidth > 0 && video.readyState >= 2) {
                confirmDecodedFrame();
              }
            };
            video.addEventListener('loadeddata', onVideoReady);
            video.addEventListener('playing', onVideoReady);
          }

          void video.play?.().catch(() => undefined);
        };

        const offer = await pc.createOffer();
        if (cancelled || fallenBack) return;
        await pc.setLocalDescription(offer);
        if (cancelled || fallenBack) return;

        if (pc.iceGatheringState === 'complete') {
          finishGather();
        } else {
          const gatherTimeoutMs = Math.min(
            DEFAULT_ICE_GATHER_TIMEOUT_MS,
            Math.max(50, Math.floor(whepTimeoutMs / 3)),
          );
          iceGatherTimer = setTimeout(finishGather, gatherTimeoutMs);
          await gatherPromise;
        }
        if (cancelled || fallenBack || !pc) return;

        offerSdp = pc.localDescription?.sdp ?? offer.sdp ?? '';
        const postUrl = buildWhepUrl(cameraId, whepTicket, whepPath);
        offerPosted = true;

        const res = await fetch(postUrl, {
          method: 'POST',
          headers: { 'Content-Type': 'application/sdp' },
          body: offerSdp,
          signal: abortController.signal,
        });
        if (cancelled || fallenBack || !pc) return;
        if (!res.ok) throw new Error(`WHEP HTTP ${res.status}`);

        const locationHeader = res.headers?.get?.('Location') ?? res.headers?.get?.('location') ?? null;
        etag = res.headers?.get?.('ETag') ?? res.headers?.get?.('etag') ?? null;
        resourceUrl = resolveWhepLocation(postUrl, locationHeader);

        if (resourceUrl && pendingTrickleCandidates.length > 0) {
          const queued = pendingTrickleCandidates.splice(0);
          for (const candidate of queued) {
            sendTrickleCandidate(candidate);
          }
        }

        const answerSdp = await res.text();
        if (cancelled || fallenBack || !pc) return;
        await pc.setRemoteDescription({ type: 'answer', sdp: answerSdp });
      } catch {
        fallbackToWs();
      }
    })();

    return () => {
      cancelled = true;
      whepActiveRef.current = false;
      teardownWhep(true);
    };
  }, [cameraId, getTicket, iceServersKey, whepEnabled, whepPath, whepTimeoutMs]);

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
        const video = videoRef.current;
        const useWhepVideo = whepActiveRef.current;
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
            skipVideoFrame: useWhepVideo,
            videoWidth: useWhepVideo && video?.videoWidth ? video.videoWidth : undefined,
            videoHeight: useWhepVideo && video?.videoHeight ? video.videoHeight : undefined,
          },
          overlayStateRef.current,
        );
      }
      if (now - lastUi >= UI_REFRESH_MS) {
        lastUi = now;
        setStats(engine.stats());
        setStale(snapshot.stale);
        setRelayDown(snapshot.relayDown);
        setHasVideo(whepActiveRef.current || snapshot.frame !== null);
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

  const effectiveHasVideo = whepActive || hasVideo;
  const statusText = whepActive
    ? null
    : status === 'live'
      ? (effectiveHasVideo ? null : LIVE_COPY.waitingVideo)
      : STATUS_TEXT[status] ?? null;
  const live = (status === 'live' && effectiveHasVideo) || whepActive;
  const showHud = toggles.hud || !compact;

  return (
    <div className={cn('flex flex-col', className)}>
      <div ref={containerRef} className="relative aspect-video w-full overflow-hidden bg-slate-900">
        <video
          ref={videoRef}
          autoPlay
          playsInline
          muted
          aria-hidden="true"
          data-testid="whep-video"
          className={cn(
            'pointer-events-none absolute inset-0 h-full w-full object-contain',
            whepActive ? 'opacity-100' : 'opacity-0',
          )}
        />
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
        {showHud && (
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
            transport={transportMode}
          />
        )}
        {!showHud && transportMode !== 'ws' && (
          <span
            data-testid="live-transport-badge"
            className={cn(
              'pointer-events-none absolute left-2 top-2 z-10 rounded border px-1.5 py-0.5 font-mono text-[9px] font-semibold tracking-wide backdrop-blur-md',
              transportMode === 'webrtc'
                ? 'border-emerald-400/40 bg-slate-950/75 text-emerald-200'
                : 'border-amber-400/40 bg-slate-950/75 text-amber-200',
            )}
          >
            {transportMode === 'webrtc' ? LIVE_COPY.transportWebRtc : LIVE_COPY.transportWsFallback}
          </span>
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
