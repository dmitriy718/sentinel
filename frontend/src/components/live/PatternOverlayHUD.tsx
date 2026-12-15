import { useId } from 'react';
import { EyeOff, Gauge } from 'lucide-react';
import { cn } from '@/lib/utils';
import { LIVE_COPY } from '@/lib/live/copy';
import type { PatternLayer } from '@/lib/live/protocol';
import { patternDisplayLabel, type PatternStageName } from '@/lib/patterns';
import StageBadge from '@/components/patterns/StageBadge';
import RiskTelemetryBadge from '@/components/live/RiskTelemetryBadge';

const METER_FILL: Record<PatternStageName, string> = {
  early_warning: 'bg-amber-400',
  alert: 'bg-orange-400',
  critical: 'bg-red-500',
  welfare: 'bg-teal-400',
  info: 'bg-sky-400',
};

/**
 * Accessible DOM HUD for the Early Warning `pt` pattern layer:
 * - Shows `"Event score (uncalibrated)"` (`role="meter"`, zero `%`) ONLY when `pt.risk` is present.
 * - Shows stage chip (icon + text; teal medical/welfare style for `welfare`).
 * - Shows shadow mode indicator (`pt.sh`) and `"Inactive (insufficient frame rate)"` badges (`pt.inactive`).
 */
export default function PatternOverlayHUD({
  pattern,
  stale = false,
  compact = false,
}: {
  pattern: PatternLayer | null;
  stale?: boolean;
  compact?: boolean;
}) {
  const meterLabelId = useId();
  if (!pattern) return null;

  const hasScore = typeof pattern.risk === 'number' && Number.isFinite(pattern.risk);
  const clampedScore = hasScore ? Math.max(0, Math.min(1, pattern.risk!)) : null;
  const stage: PatternStageName = pattern.stage ?? 'early_warning';
  const inactiveList = pattern.inactive ?? [];
  const isShadow = Boolean(pattern.sh);

  if (!hasScore && !isShadow && inactiveList.length === 0) return null;

  return (
    <div
      className={cn(
        'pointer-events-auto absolute right-2 top-2 z-10 flex max-w-[min(20rem,calc(100%-1rem))] flex-col items-end gap-1.5 font-mono text-[10px] text-slate-200',
        compact && 'max-w-[14rem]',
        stale && 'opacity-70 grayscale',
      )}
      role="region"
      aria-label="Early Warning live status"
    >
      {isShadow && (
        <span
          className="inline-flex items-center gap-1 rounded-md border border-indigo-400/35 bg-slate-950/85 px-2 py-1 text-[10px] font-semibold text-indigo-200 shadow backdrop-blur-md"
          data-testid="live-pattern-shadow"
        >
          <EyeOff className="h-3 w-3 shrink-0" aria-hidden="true" />
          <span>{LIVE_COPY.shadowPilot}</span>
        </span>
      )}

      {clampedScore !== null && (
        <div
          className="w-56 max-w-full rounded-lg border border-white/15 bg-slate-950/85 px-2.5 py-2 shadow-lg backdrop-blur-md"
          data-testid="live-pattern-score-card"
        >
          <div className="mb-1.5 flex items-center justify-between gap-2">
            <StageBadge stage={stage} size="xs" />
            <span className="tabular-nums font-semibold text-slate-100">
              {clampedScore.toFixed(2)}
            </span>
          </div>
          <div className="mb-1 flex items-center gap-1 text-[10px] text-slate-300">
            <Gauge className="h-3 w-3 shrink-0 text-slate-400" aria-hidden="true" />
            <span id={meterLabelId}>{LIVE_COPY.eventScore}</span>
          </div>
          <div
            role="meter"
            tabIndex={0}
            aria-labelledby={meterLabelId}
            aria-valuemin={0}
            aria-valuemax={1}
            aria-valuenow={Number(clampedScore.toFixed(2))}
            aria-valuetext={`${clampedScore.toFixed(2)} out of 1.00, uncalibrated`}
            className="h-2 w-full overflow-hidden rounded-full bg-slate-800 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-400"
          >
            <div
              className={cn('h-full w-full origin-left transition-transform duration-150', METER_FILL[stage])}
              style={{ transform: `scaleX(${clampedScore.toFixed(3)})` }}
            />
          </div>
          {pattern.rk && <RiskTelemetryBadge telemetry={pattern.rk} compact={compact} />}
        </div>
      )}

      {!compact && inactiveList.length > 0 && (
        <div className="flex flex-col items-end gap-1" data-testid="live-pattern-inactive">
          {inactiveList.map((pat) => (
            <span
              key={pat}
              className="inline-flex items-center gap-1 rounded-md border border-slate-600/60 bg-slate-950/85 px-2 py-0.5 text-[10px] text-slate-300 shadow backdrop-blur-md"
            >
              <span className="font-semibold text-slate-200">{patternDisplayLabel(pat)}:</span>{' '}
              <span>{LIVE_COPY.inactiveLowFps}</span>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
