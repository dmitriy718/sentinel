import { Activity } from 'lucide-react';
import { cn } from '@/lib/utils';
import type { PatternRiskTelemetry } from '@/lib/live/protocol';

function clampFinite(value: unknown, min: number, max: number): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  return Math.max(min, Math.min(max, value));
}

/**
 * Compact DOM telemetry strip for Anytime-Valid E-Process & Conformal Risk (`pt.rk`).
 * Shows decimal values only (`e-ratio`, `conf p`, `epi sd`) with zero percentage signs
 * and zero prohibited operator words.
 */
export default function RiskTelemetryBadge({
  telemetry,
  compact = false,
}: {
  telemetry?: PatternRiskTelemetry | null;
  compact?: boolean;
}) {
  if (!telemetry) return null;

  const er = clampFinite(telemetry.er, 0, 1);
  const cp = clampFinite(telemetry.cp, 0, 1);
  const es = clampFinite(telemetry.es, 0, 9.99);
  if (er === null || cp === null || es === null) return null;

  return (
    <div
      role="group"
      aria-label="Sequential risk telemetry"
      data-testid="live-risk-telemetry-badge"
      className={cn(
        'mt-1.5 rounded-md border border-slate-700/70 bg-slate-900/90 px-2 py-1.5 font-mono text-[10px] text-slate-200',
        compact && 'px-1.5 py-1',
      )}
    >
      <div className="mb-1 flex items-center justify-between gap-1.5 text-slate-300">
        <span className="inline-flex items-center gap-1 font-semibold text-sky-300">
          <Activity className="h-3 w-3 shrink-0" aria-hidden="true" />
          <span>e-ratio</span>
        </span>
        <span className="tabular-nums font-semibold text-slate-100" data-testid="live-risk-er">
          {er.toFixed(2)}
        </span>
      </div>
      <div className="mb-1.5 h-1 w-full overflow-hidden rounded-full bg-slate-800" aria-hidden="true">
        <div
          className="h-full w-full origin-left bg-sky-400 transition-transform duration-150"
          style={{ transform: `scaleX(${er.toFixed(3)})` }}
        />
      </div>
      <div className="flex items-center justify-between gap-2 text-[10px] text-slate-300">
        <span className="tabular-nums" data-testid="live-risk-cp">
          conf p {cp.toFixed(3)}
        </span>
        <span className="tabular-nums" data-testid="live-risk-es">
          epi sd {es.toFixed(2)}
        </span>
      </div>
    </div>
  );
}
