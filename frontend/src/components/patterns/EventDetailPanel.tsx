import { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { Check, ExternalLink, EyeOff, FileText, Film, Gauge, Loader2, X } from 'lucide-react';
import { cn } from '@/lib/utils';
import { patterns as patternsApi, type PatternEventDetail } from '@/lib/api';
import {
  FEEDBACK_LABEL_OPTIONS,
  SOP_FOOTER,
  feedbackLabelText,
  formatShortDate,
  patternDisplayLabel,
  reasonCodeLabel,
  reasonOptionsForPattern,
  type PatternFeedbackLabel,
  type PatternReasonCode,
  type PatternStageName,
} from '@/lib/patterns';
import StageBadge from './StageBadge';

const METER_FILL: Record<PatternStageName, string> = {
  early_warning: 'bg-amber-400',
  alert: 'bg-orange-400',
  critical: 'bg-red-500',
  welfare: 'bg-teal-400',
  info: 'bg-sky-400',
};

const LEVEL_BADGE: Record<string, string> = {
  high: 'border-amber-400/35 bg-amber-500/15 text-amber-200',
  medium: 'border-sky-400/30 bg-sky-500/10 text-sky-200',
  low: 'border-slate-600 bg-slate-800 text-slate-300',
};

function formatDetailConfirmedRate(confirmed: NonNullable<PatternEventDetail['confirmed_rate']>): string {
  const normalized = confirmed.text.includes('similar alerts here were confirmed')
    ? confirmed.text
    : confirmed.text.replace('similar alerts were confirmed', 'similar alerts here were confirmed');
  return `${normalized} (N=${confirmed.n}, calibrated ${formatShortDate(confirmed.date)})`;
}

export default function EventDetailPanel({
  detail,
  role,
  onClose,
  onFeedbackSaved,
}: {
  detail: PatternEventDetail;
  role: string;
  onClose?: () => void;
  onFeedbackSaved: () => void;
}) {
  const meterLabelId = useId();
  const canReview = role === 'owner' || role === 'admin';
  const myEntry = detail.feedback_entries?.find((e) => e.mine) ?? null;

  const [selectedLabel, setSelectedLabel] = useState<PatternFeedbackLabel | null>(
    (detail.feedback.mine as PatternFeedbackLabel | null) ?? null,
  );
  const [selectedReason, setSelectedReason] = useState<PatternReasonCode | null>(
    (myEntry?.reason_code as PatternReasonCode | null) ?? null,
  );
  const [saving, setSaving] = useState(false);
  const [feedbackError, setFeedbackError] = useState<string | null>(null);
  const [feedbackSuccess, setFeedbackSuccess] = useState<string | null>(null);

  const reasonOptions = reasonOptionsForPattern(detail.pattern);
  const clampedScore = Math.max(0, Math.min(1, detail.score));
  const stageKey = (detail.stage in METER_FILL ? detail.stage : 'early_warning') as PatternStageName;

  const handleSaveFeedback = async () => {
    if (!selectedLabel) return;
    setSaving(true);
    setFeedbackError(null);
    setFeedbackSuccess(null);
    try {
      await patternsApi.postFeedback(detail.id, {
        label: selectedLabel,
        reason_code: selectedReason,
      });
      setFeedbackSuccess('Feedback recorded.');
      onFeedbackSaved();
    } catch (err: unknown) {
      const detailMsg = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setFeedbackError(typeof detailMsg === 'string' ? detailMsg : 'Could not save feedback.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <aside
      aria-label="Event details"
      className="glass-card overflow-hidden"
      data-testid="event-detail-panel"
    >
      {/* Header */}
      <div className="flex items-start justify-between gap-3 border-b border-slate-700/60 p-4">
        <div className="space-y-1.5">
          <div className="flex flex-wrap items-center gap-2">
            <StageBadge stage={detail.stage} />
            {detail.shadow && (
              <span className="inline-flex items-center gap-1 rounded-full border border-indigo-400/35 bg-indigo-500/15 px-2 py-0.5 text-[10px] font-semibold text-indigo-200">
                <EyeOff className="h-3 w-3" aria-hidden="true" />
                Shadow pilot
              </span>
            )}
            {detail.timeline_only && (
              <span className="rounded-full border border-slate-500/40 bg-slate-800 px-2 py-0.5 text-[10px] font-medium text-slate-300">
                Timeline only
              </span>
            )}
            {detail.delayed && (
              <span className="rounded-full border border-amber-400/30 bg-amber-500/10 px-2 py-0.5 text-[10px] font-medium text-amber-200">
                Delayed
              </span>
            )}
          </div>
          <h3 className="text-base font-bold text-slate-100">
            {detail.label || patternDisplayLabel(detail.pattern)}
          </h3>
          <p className="text-xs text-slate-400">
            {detail.camera_name ?? `Camera ${detail.camera_id}`}
            {detail.created_at ? ` · ${new Date(detail.created_at).toLocaleString()}` : ''}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Link
            to={`/live?camera_id=${detail.camera_id}`}
            className="btn-secondary inline-flex items-center gap-1.5 px-3 py-1.5 text-xs"
          >
            <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
            Watch live
          </Link>
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              className="btn-ghost p-1.5"
              aria-label="Close event details"
            >
              <X className="h-4 w-4" aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      {/* Video Clip */}
      <div className="aspect-video bg-slate-900/90 flex items-center justify-center overflow-hidden border-b border-slate-800">
        {detail.has_clip && detail.clip_url ? (
          <video
            key={detail.clip_url}
            src={detail.clip_url}
            controls
            playsInline
            className="h-full w-full object-contain"
            aria-label={`Recorded clip for ${detail.label || patternDisplayLabel(detail.pattern)}`}
          />
        ) : (
          <div className="flex flex-col items-center gap-2 p-6 text-center text-slate-400">
            <Film className="h-8 w-8 text-slate-600" aria-hidden="true" />
            <p className="text-xs">No video clip available for this event</p>
          </div>
        )}
      </div>

      <div className="space-y-4 p-4">
        {/* Event Score Meter (decimal only, never %) */}
        <div className="rounded-lg border border-slate-700/60 bg-slate-900/50 p-3">
          <div className="mb-1.5 flex items-center justify-between gap-2 text-xs">
            <span id={meterLabelId} className="flex items-center gap-1.5 font-medium text-slate-200">
              <Gauge className="h-3.5 w-3.5 text-slate-400" aria-hidden="true" />
              {detail.calibrated ? 'Event score (site-calibrated)' : 'Event score (uncalibrated)'}
            </span>
            <span className="font-mono font-semibold text-slate-100">
              {clampedScore.toFixed(2)}{' '}
              <span className="font-normal text-slate-400">(threshold {detail.threshold.toFixed(2)})</span>
            </span>
          </div>
          <div
            role="meter"
            tabIndex={0}
            aria-labelledby={meterLabelId}
            aria-valuemin={0}
            aria-valuemax={1}
            aria-valuenow={Number(clampedScore.toFixed(2))}
            aria-valuetext={`${clampedScore.toFixed(2)} out of 1.00, threshold ${detail.threshold.toFixed(2)}`}
            className="h-2 w-full overflow-hidden rounded-full bg-slate-800 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-400"
          >
            <div
              className={cn('h-full w-full origin-left', METER_FILL[stageKey])}
              style={{ transform: `scaleX(${clampedScore.toFixed(3)})` }}
            />
          </div>

          {detail.confirmed_rate && (
            <p
              className="mt-2 rounded border border-teal-400/30 bg-teal-500/10 px-2.5 py-1.5 text-xs text-teal-200"
              data-testid="event-confirmed-rate"
            >
              {formatDetailConfirmedRate(detail.confirmed_rate)}
            </p>
          )}
        </div>

        {/* Contributing Physical Signals */}
        <div>
          <h4 className="section-label mb-2">Contributing physical signals</h4>
          {detail.signals.length === 0 ? (
            <p className="text-xs text-slate-400">No individual signal breakdown recorded.</p>
          ) : (
            <ul className="space-y-1.5">
              {detail.signals.map((sig) => (
                <li
                  key={sig.name}
                  className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-900/40 px-3 py-1.5 text-xs"
                >
                  <span className="text-slate-200">{sig.label}</span>
                  <span
                    className={cn(
                      'rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase',
                      LEVEL_BADGE[sig.level] ?? LEVEL_BADGE.low,
                    )}
                  >
                    {sig.level}
                  </span>
                </li>
              ))}
            </ul>
          )}
          <div className="mt-2 flex flex-wrap gap-3 text-xs text-slate-400">
            <span>People in group: {detail.group_size}</span>
            <span>Effective pose rate: {detail.effective_fps.toFixed(1)} fps</span>
            {detail.escalation_count > 0 && <span>Escalations: {detail.escalation_count}</span>}
          </div>
        </div>

        {/* Stage SOP Playbook Card + Permanent Non-Editable Footer */}
        <div
          className="rounded-xl border border-slate-700/70 bg-slate-900/60 p-3.5"
          data-testid="event-sop-card"
        >
          <div className="mb-1.5 flex items-center justify-between gap-2">
            <span className="section-label flex items-center gap-1.5">
              <FileText className="h-3.5 w-3.5 text-horizon-400" aria-hidden="true" />
              Stage Playbook (SOP v{detail.sop.version})
            </span>
            <StageBadge stage={detail.sop.stage} size="xs" />
          </div>
          <p className="whitespace-pre-line text-sm text-slate-100">{detail.sop.text}</p>
          <p
            className="mt-3 border-t border-slate-700/60 pt-2 text-xs font-medium text-amber-200/90"
            data-testid="sop-fixed-footer"
          >
            {detail.sop.footer || SOP_FOOTER}
          </p>
        </div>

        {/* Structured Operator Feedback (zero free-text input) */}
        <div className="rounded-xl border border-slate-700/70 bg-slate-900/40 p-3.5" data-testid="event-feedback-section">
          <div className="mb-2 flex items-center justify-between gap-2">
            <h4 className="section-label">Structured review feedback</h4>
            {detail.resolved_label && (
              <span className="text-[11px] text-slate-300">
                Resolved: <strong className="text-slate-100">{feedbackLabelText(detail.resolved_label)}</strong>
              </span>
            )}
          </div>

          {!canReview ? (
            <p className="text-xs text-slate-400" data-testid="viewer-feedback-note">
              Event review feedback is managed by owners and administrators.
            </p>
          ) : (
            <div className="space-y-3">
              <div role="group" aria-label="Review outcome" className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
                {FEEDBACK_LABEL_OPTIONS.map((opt) => {
                  const active = selectedLabel === opt.value;
                  return (
                    <button
                      key={opt.value}
                      type="button"
                      aria-pressed={active}
                      onClick={() => setSelectedLabel(opt.value)}
                      className={cn(
                        'flex flex-col items-start rounded-lg border px-3 py-2 text-left text-xs transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-horizon-400',
                        active
                          ? 'border-horizon-400/60 bg-horizon-500/15 text-slate-100'
                          : 'border-slate-700/70 bg-slate-900/60 text-slate-300 hover:border-slate-600',
                      )}
                    >
                      <span className="font-semibold">{opt.label}</span>
                      <span className="text-[11px] text-slate-400">{opt.description}</span>
                    </button>
                  );
                })}
              </div>

              <div>
                <p className="mb-1.5 text-xs font-medium text-slate-300">
                  {detail.pattern === 'person_down' ? 'Welfare check reason code (optional)' : 'Activity reason code (optional)'}
                </p>
                <div role="group" aria-label="Reason code" className="flex flex-wrap gap-1.5">
                  {reasonOptions.map((opt) => {
                    const active = selectedReason === opt.code;
                    return (
                      <button
                        key={opt.code}
                        type="button"
                        aria-pressed={active}
                        onClick={() => setSelectedReason(active ? null : opt.code)}
                        className={cn(
                          'rounded-full border px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-horizon-400',
                          active
                            ? 'border-teal-400/50 bg-teal-500/20 text-teal-100'
                            : 'border-slate-700 bg-slate-800/80 text-slate-300 hover:border-slate-500',
                        )}
                      >
                        {opt.label}
                      </button>
                    );
                  })}
                </div>
              </div>

              {feedbackError && (
                <p role="alert" className="text-xs text-red-400">
                  {feedbackError}
                </p>
              )}
              {feedbackSuccess && (
                <p role="status" className="text-xs text-emerald-300">
                  {feedbackSuccess}
                </p>
              )}

              <button
                type="button"
                disabled={!selectedLabel || saving}
                onClick={() => void handleSaveFeedback()}
                className="btn-primary inline-flex items-center gap-1.5 px-3.5 py-2 text-xs"
              >
                {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" /> : <Check className="h-3.5 w-3.5" aria-hidden="true" />}
                Save feedback
              </button>

              {detail.feedback_entries && detail.feedback_entries.length > 0 && (
                <div className="border-t border-slate-800 pt-2">
                  <p className="mb-1 text-[11px] font-medium text-slate-400">Recorded reviews</p>
                  <ul className="space-y-1 text-xs text-slate-300">
                    {detail.feedback_entries.map((entry, idx) => (
                      <li key={`${entry.reviewer_role}-${idx}`} className="flex flex-wrap items-center gap-1.5">
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] uppercase text-slate-300">
                          {entry.reviewer_role}
                        </span>
                        <span>{feedbackLabelText(entry.label)}</span>
                        {entry.reason_code && (
                          <span className="text-slate-400">· {reasonCodeLabel(entry.reason_code)}</span>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </aside>
  );
}
