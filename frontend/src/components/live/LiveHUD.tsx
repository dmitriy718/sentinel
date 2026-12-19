import { cn } from '@/lib/utils';
import type { HudStats } from '@/lib/live/engine';
import { LIVE_COPY, MODE_DESCRIPTIONS, MODE_LABELS } from '@/lib/live/copy';
import type { LiveModeName } from '@/lib/live/protocol';
import type { OverlayToggles } from '@/lib/live/renderer';
import type { LiveTransportMode } from '@/lib/live/whep';

export type HudToggles = OverlayToggles & { hud: boolean };

export interface HudGpuTelemetry {
  vramMb?: number;
  voiTier?: string;
  gpuTempC?: number;
}

function Sparkline({ values }: { values: number[] }) {
  if (values.length < 2) return <span className="inline-block h-3 w-12" aria-hidden />;
  const max = Math.max(...values, 1);
  const points = values
    .map((value, index) => `${(index / (values.length - 1)) * 48},${12 - (value / max) * 11}`)
    .join(' ');
  return (
    <svg width="48" height="12" viewBox="0 0 48 12" aria-hidden className="inline-block align-middle">
      <polyline points={points} fill="none" stroke="currentColor" strokeWidth="1.2" />
    </svg>
  );
}

export default function LiveHUD({
  stats,
  mode,
  allowedModes,
  onModeChange,
  toggles,
  onToggle,
  reducedMotion,
  live,
  stale,
  compact = false,
  gpuTelemetry,
  transport = 'ws',
}: {
  stats: HudStats;
  mode: LiveModeName;
  allowedModes: LiveModeName[];
  onModeChange: (mode: LiveModeName) => void;
  toggles: HudToggles;
  onToggle: (key: keyof HudToggles) => void;
  reducedMotion: boolean;
  live: boolean;
  stale: boolean;
  compact?: boolean;
  gpuTelemetry?: HudGpuTelemetry;
  transport?: LiveTransportMode;
}) {
  const aiFps = stats.aiFps ?? 0;
  const beat = live && !stale && aiFps > 0 && !reducedMotion
    ? { animationDuration: `${Math.max(0.05, 1 / aiFps).toFixed(3)}s` }
    : undefined;
  const effective = reducedMotion ? 'guard' : mode;
  return (
    <div
      className={cn(
        'pointer-events-auto absolute left-2 top-2 z-10 max-w-[calc(100%-1rem)] rounded-lg border border-white/10 bg-slate-950/70 px-2.5 py-1.5 font-mono text-[10px] text-slate-200 shadow-lg backdrop-blur-md',
        stale && 'opacity-70 grayscale',
      )}
      role="group"
      aria-label="AI Vision status"
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="flex items-center gap-1.5 font-semibold tracking-wider">
          {LIVE_COPY.hudTitle}
          <span
            className={cn('inline-block h-2 w-2 rounded-full', live && !stale ? 'bg-emerald-400' : 'bg-slate-500', beat && 'live-heartbeat')}
            style={beat}
            title={LIVE_COPY.heartbeat}
            aria-label={LIVE_COPY.heartbeat}
            role="img"
          />
          <span className={live && !stale ? 'text-emerald-300' : 'text-slate-400'}>{LIVE_COPY.live}</span>
          {transport === 'webrtc' && (
            <span
              data-testid="live-transport-badge"
              className="rounded border border-emerald-400/40 bg-emerald-500/15 px-1.5 py-0.5 text-[9px] font-semibold tracking-wide text-emerald-200"
            >
              {LIVE_COPY.transportWebRtc}
            </span>
          )}
          {transport === 'ws_fallback' && (
            <span
              data-testid="live-transport-badge"
              className="rounded border border-amber-400/40 bg-amber-500/15 px-1.5 py-0.5 text-[9px] font-semibold tracking-wide text-amber-200"
            >
              {LIVE_COPY.transportWsFallback}
            </span>
          )}
        </span>
        {toggles.hud && (
          <>
            <span>{LIVE_COPY.videoFps} {stats.videoFps.toFixed(0)} fps</span>
            <span>{LIVE_COPY.aiFps} {stats.aiFps === null ? '–' : stats.aiFps.toFixed(1)} fps</span>
            {!compact && (
              <span className="flex items-center gap-1 text-sky-300">
                {LIVE_COPY.gpuMs} {stats.gpuMs === null ? '–' : stats.gpuMs.toFixed(1)}
                <Sparkline values={stats.gpuHistory} />
              </span>
            )}
            {effective !== 'cinematic' && <span>{stats.tracked} {LIVE_COPY.tracked}</span>}
            {effective === 'analyst' && stats.facesKnown !== null && (
              <span>{stats.facesKnown} {LIVE_COPY.facesKnown} · {stats.facesNew ?? 0} {LIVE_COPY.facesNew}</span>
            )}
            {effective === 'analyst' && !compact && gpuTelemetry && (
              <>
                {typeof gpuTelemetry.vramMb === 'number' && Number.isFinite(gpuTelemetry.vramMb) && (
                  <span className="rounded bg-slate-800/80 px-1.5 py-0.5 text-slate-200">
                    VRAM {Math.round(gpuTelemetry.vramMb)} MB
                  </span>
                )}
                {Boolean(gpuTelemetry.voiTier) && (
                  <span className="rounded bg-slate-800/80 px-1.5 py-0.5 text-sky-200">
                    VoI {gpuTelemetry.voiTier}
                  </span>
                )}
                {typeof gpuTelemetry.gpuTempC === 'number' && Number.isFinite(gpuTelemetry.gpuTempC) && (
                  <span className="rounded bg-slate-800/80 px-1.5 py-0.5 text-amber-200">
                    GPU {Math.round(gpuTelemetry.gpuTempC)}°C
                  </span>
                )}
              </>
            )}
          </>
        )}
      </div>
      {!compact && (
        <div className="mt-1.5 flex flex-wrap items-center gap-1">
          <div role="radiogroup" aria-label="Overlay mode" className="flex gap-0.5 rounded-md bg-slate-800/80 p-0.5">
            {(['guard', 'analyst', 'cinematic'] as LiveModeName[]).map((option) => {
              const allowed = allowedModes.includes(option) && !(reducedMotion && option !== 'guard');
              return (
                <button
                  key={option}
                  type="button"
                  role="radio"
                  aria-checked={effective === option}
                  disabled={!allowed}
                  onClick={() => onModeChange(option)}
                  title={
                    reducedMotion && option !== 'guard'
                      ? LIVE_COPY.reducedMotion
                      : !allowedModes.includes(option)
                        ? LIVE_COPY.analystOnly
                        : MODE_DESCRIPTIONS[option]
                  }
                  className={cn(
                    'rounded px-1.5 py-0.5 text-[10px] font-semibold',
                    effective === option ? 'bg-sky-500/30 text-sky-100' : 'text-slate-300 hover:bg-slate-700',
                    !allowed && 'cursor-not-allowed opacity-40 hover:bg-transparent',
                  )}
                >
                  {MODE_LABELS[option]}
                </button>
              );
            })}
          </div>
          {(Object.keys(LIVE_COPY.toggles) as Array<keyof HudToggles>).map((key) => {
            const on = toggles[key] ?? (key === 'patterns');
            return (
              <button
                key={key}
                type="button"
                aria-pressed={on}
                onClick={() => onToggle(key)}
                className={cn(
                  'rounded px-1.5 py-0.5 text-[10px]',
                  on ? 'bg-slate-700 text-slate-100' : 'text-slate-400 hover:bg-slate-800',
                )}
              >
                {LIVE_COPY.toggles[key]}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
