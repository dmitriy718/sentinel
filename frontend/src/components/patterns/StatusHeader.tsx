import { Activity, AlertTriangle, CheckCircle2, Cpu, EyeOff, ShieldAlert } from 'lucide-react';
import { cn } from '@/lib/utils';
import type { PatternStatusResponse } from '@/lib/api';
import { formatShortDate, patternDisplayLabel } from '@/lib/patterns';

export default function StatusHeader({ status }: { status: PatternStatusResponse }) {
  const { inference } = status;
  const breakerState = inference.breaker?.state ?? 'closed';
  const activeCurrentCals = status.calibrations.filter((c) => c.current);
  const selfApprovedCount = activeCurrentCals.filter((c) => c.self_approved).length;
  const enabledCams = status.cameras.filter((c) => c.enabled).length;
  const shadowCams = status.cameras.filter((c) => c.shadow).length;

  return (
    <section aria-label="Early Warning system status" className="space-y-3">
      {status.kill_switch && (
        <div
          role="alert"
          className="flex items-start gap-3 rounded-xl border border-red-500/30 bg-red-500/10 p-3.5 text-sm text-red-200"
          data-testid="kill-switch-banner"
        >
          <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-red-400" aria-hidden="true" />
          <div>
            <p className="font-semibold">Early Warning is turned off in installation configuration</p>
            <p className="mt-0.5 text-xs text-red-200/80">
              All cameras fail closed while the global configuration toggle is off.
            </p>
          </div>
        </div>
      )}

      {status.provenance === 'pending_signoff' && (
        <div
          role="note"
          className="flex items-start gap-3 rounded-xl border border-amber-400/30 bg-amber-500/10 p-3.5 text-sm text-amber-100"
          data-testid="provenance-notice"
        >
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-amber-300" aria-hidden="true" />
          <div>
            <p className="font-semibold">
              Pose model provenance: pending legal sign-off (<code className="text-xs">pending_signoff</code>)
            </p>
            <p className="mt-0.5 text-xs text-amber-200/85">
              Scores use documented priors unless a site calibration is active. Always confirm on the live camera feed before acting.
            </p>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        {/* Inference Engine Card */}
        <div className="glass-card p-4" data-testid="inference-status-card">
          <div className="flex items-center justify-between gap-2">
            <span className="section-label flex items-center gap-1.5">
              <Cpu className="h-3.5 w-3.5 text-horizon-400" aria-hidden="true" />
              Pose Inference Engine
            </span>
            <span
              className={cn(
                'inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-semibold',
                inference.running
                  ? 'border-emerald-400/35 bg-emerald-500/15 text-emerald-200'
                  : 'border-slate-500/40 bg-slate-800 text-slate-300',
              )}
            >
              <span
                className={cn(
                  'h-1.5 w-1.5 rounded-full',
                  inference.running ? 'bg-emerald-400' : 'bg-slate-400',
                )}
                aria-hidden="true"
              />
              {inference.running ? 'Running' : 'Not running'}
            </span>
          </div>
          <dl className="mt-3 space-y-1 text-xs text-slate-300">
            <div className="flex justify-between gap-2">
              <dt className="text-slate-400">Provider</dt>
              <dd className="font-mono text-slate-200">{inference.provider ?? 'CUDA required'}</dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-slate-400">Model</dt>
              <dd className="truncate font-mono text-slate-200" title={status.model_id}>
                {status.model_id}
              </dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-slate-400">Circuit breaker</dt>
              <dd
                className={cn(
                  'font-mono',
                  breakerState === 'open'
                    ? 'text-red-300'
                    : breakerState === 'half_open'
                      ? 'text-amber-300'
                      : 'text-emerald-300',
                )}
              >
                {breakerState}
                {typeof inference.breaker?.retry_in_s === 'number'
                  ? ` (retry ${Math.ceil(inference.breaker.retry_in_s)}s)`
                  : ''}
              </dd>
            </div>
          </dl>
          {!inference.running && inference.reason && (
            <p className="mt-2 text-xs text-amber-300">{inference.reason}</p>
          )}
          {inference.last_error && (
            <p className="mt-1 text-xs text-red-300">Last error: {inference.last_error}</p>
          )}
        </div>

        {/* Camera Coverage Card */}
        <div className="glass-card p-4" data-testid="camera-coverage-card">
          <div className="flex items-center justify-between gap-2">
            <span className="section-label flex items-center gap-1.5">
              <Activity className="h-3.5 w-3.5 text-sky-400" aria-hidden="true" />
              Camera Coverage
            </span>
            <span className="text-xs font-semibold text-slate-200">
              {enabledCams}/{status.cameras.length} active
            </span>
          </div>
          <div className="mt-3 space-y-1.5 text-xs text-slate-300">
            <div className="flex justify-between">
              <span className="text-slate-400">Shadow pilot cameras</span>
              <span className="inline-flex items-center gap-1 font-medium text-indigo-200">
                <EyeOff className="h-3 w-3" aria-hidden="true" />
                {shadowCams}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-400">Scorer version</span>
              <span className="font-mono text-slate-200">{status.scorer_version}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-400">Provenance</span>
              <span className="font-mono text-slate-200">{status.provenance}</span>
            </div>
          </div>
        </div>

        {/* Active Calibrations Card */}
        <div className="glass-card p-4" data-testid="calibrations-summary-card">
          <div className="flex items-center justify-between gap-2">
            <span className="section-label flex items-center gap-1.5">
              <CheckCircle2 className="h-3.5 w-3.5 text-teal-400" aria-hidden="true" />
              Site Calibrations
            </span>
            <span className="text-xs font-semibold text-slate-200">
              {activeCurrentCals.length} active
            </span>
          </div>
          {status.calibrations.length === 0 ? (
            <p className="mt-3 text-xs text-slate-400">
              No active site calibrations yet. Using documented priors (uncalibrated scores).
            </p>
          ) : (
            <ul className="mt-2.5 max-h-24 space-y-1.5 overflow-y-auto text-xs">
              {status.calibrations.map((cal) => (
                <li key={cal.id} className="flex flex-wrap items-center justify-between gap-1 text-slate-200">
                  <span className="truncate font-medium">
                    {patternDisplayLabel(cal.pattern)} ({cal.kind}, N={cal.n_events})
                  </span>
                  <span className="flex items-center gap-1">
                    {cal.self_approved && (
                      <span className="rounded border border-amber-400/35 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-200">
                        Self-approved
                      </span>
                    )}
                    {!cal.current ? (
                      <span className="rounded border border-slate-500/40 bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-400">
                        Stale
                      </span>
                    ) : (
                      <span className="text-[10px] text-slate-400">{formatShortDate(cal.activated_at)}</span>
                    )}
                  </span>
                </li>
              ))}
            </ul>
          )}
          {selfApprovedCount > 0 && (
            <p className="mt-2 text-[11px] text-amber-300">
              {selfApprovedCount} single-owner self-approved calibration{selfApprovedCount === 1 ? '' : 's'} active.
            </p>
          )}
        </div>
      </div>
    </section>
  );
}
