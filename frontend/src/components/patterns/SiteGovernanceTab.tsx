import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Check,
  Download,
  FileText,
  Loader2,
  Lock,
  RotateCcw,
  Save,
  Upload,
  XCircle,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import {
  patterns as patternsApi,
  type PatternCalibrationOverview,
  type PatternSamplingResponse,
  type PatternSopResponse,
} from '@/lib/api';
import {
  DEFAULT_SOPS,
  PATTERN_CATALOG,
  PATTERN_KEYS,
  PATTERN_STAGES,
  SOP_FOOTER,
  SOP_MAX_BYTES,
  STAGE_PRESENTATION,
  formatConfirmedRateBanner,
  formatShortDate,
  patternDisplayLabel,
} from '@/lib/patterns';
import StageBadge from './StageBadge';

function extractError(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (
    detail &&
    typeof detail === 'object' &&
    'reason' in detail &&
    typeof (detail as { reason?: unknown }).reason === 'string'
  ) {
    return (detail as { reason: string }).reason;
  }
  return fallback;
}

function utf8Bytes(text: string): number {
  return new TextEncoder().encode(text).length;
}

export interface SiteOption {
  id: number;
  label: string;
}

export default function SiteGovernanceTab({
  sites,
  role,
  onChanged,
}: {
  sites: SiteOption[];
  role: string;
  onChanged: () => void;
}) {
  const isOwner = role === 'owner';
  const isManager = role === 'owner' || role === 'admin';

  const [selectedSiteId, setSelectedSiteId] = useState<number | null>(() =>
    sites.length > 0 ? sites[0].id : null,
  );
  const effectiveSiteId = selectedSiteId ?? (sites.length > 0 ? sites[0].id : null);

  // SOP state (viewer+)
  const [sop, setSop] = useState<PatternSopResponse | null>(null);
  const [sopDraft, setSopDraft] = useState<Record<string, string>>({});
  const [sopSaving, setSopSaving] = useState(false);
  const [sopMessage, setSopMessage] = useState<string | null>(null);
  const [sopError, setSopError] = useState<string | null>(null);

  // Sampling & DPIA state (owner/admin)
  const [sampling, setSampling] = useState<PatternSamplingResponse | null>(null);
  const [samplingBusy, setSamplingBusy] = useState(false);
  const [dpiaFile, setDpiaFile] = useState<File | null>(null);
  const [dpiaBusy, setDpiaBusy] = useState(false);
  const [dpiaMessage, setDpiaMessage] = useState<string | null>(null);
  const [dpiaError, setDpiaError] = useState<string | null>(null);

  // Calibration state (owner/admin)
  const [calibration, setCalibration] = useState<PatternCalibrationOverview | null>(null);
  const [calBusyId, setCalBusyId] = useState<number | 'propose' | null>(null);
  const [proposePattern, setProposePattern] = useState<string>('rapid_approach');
  const [proposeUseSamples, setProposeUseSamples] = useState(false);
  const [calMessage, setCalMessage] = useState<string | null>(null);
  const [calError, setCalError] = useState<string | null>(null);

  const loadSampling = useCallback(async (siteId: number) => {
    const { data } = await patternsApi.getSampling(siteId);
    setSampling(data);
  }, []);

  const loadCalibration = useCallback(async () => {
    const { data } = await patternsApi.getCalibration();
    setCalibration(data);
  }, []);

  useEffect(() => {
    if (effectiveSiteId === null) return;
    let active = true;
    patternsApi
      .getSop(effectiveSiteId)
      .then(({ data }) => {
        if (!active) return;
        setSop(data);
        setSopError(null);
        const nextDraft: Record<string, string> = {};
        for (const stage of PATTERN_STAGES) {
          nextDraft[stage] = data.stages[stage]?.text ?? DEFAULT_SOPS[stage];
        }
        setSopDraft(nextDraft);
      })
      .catch((err) => {
        if (active) setSopError(extractError(err, 'Could not load site playbooks.'));
      });
    if (isManager) {
      patternsApi
        .getSampling(effectiveSiteId)
        .then(({ data }) => {
          if (active) setSampling(data);
        })
        .catch((err) => {
          if (active) setDpiaError(extractError(err, 'Could not load site sampling and DPIA settings.'));
        });
    }
    return () => {
      active = false;
    };
  }, [effectiveSiteId, isManager]);

  useEffect(() => {
    if (!isManager) return;
    let active = true;
    patternsApi
      .getCalibration()
      .then(({ data }) => {
        if (active) {
          setCalibration(data);
          setCalError(null);
        }
      })
      .catch((err) => {
        if (active) setCalError(extractError(err, 'Could not load calibration overview.'));
      });
    return () => {
      active = false;
    };
  }, [isManager]);

  const sopOverLimitStage = useMemo(() => {
    for (const stage of PATTERN_STAGES) {
      if (utf8Bytes(sopDraft[stage] ?? '') > SOP_MAX_BYTES) return stage;
    }
    return null;
  }, [sopDraft]);

  const handleSaveSop = async () => {
    if (effectiveSiteId === null || sopOverLimitStage) return;
    setSopSaving(true);
    setSopError(null);
    setSopMessage(null);
    try {
      const stagesPayload: Record<string, string | null> = {};
      for (const stage of PATTERN_STAGES) {
        const text = (sopDraft[stage] ?? '').trim();
        stagesPayload[stage] = text === DEFAULT_SOPS[stage] ? null : text;
      }
      const { data } = await patternsApi.putSop(effectiveSiteId, stagesPayload);
      setSop(data);
      const nextDraft: Record<string, string> = {};
      for (const stage of PATTERN_STAGES) {
        nextDraft[stage] = data.stages[stage]?.text ?? DEFAULT_SOPS[stage];
      }
      setSopDraft(nextDraft);
      setSopMessage(`Saved site playbooks (version ${data.version}).`);
      onChanged();
    } catch (err) {
      setSopError(extractError(err, 'Could not save site playbooks.'));
    } finally {
      setSopSaving(false);
    }
  };

  const handleToggleSampling = async (next: boolean) => {
    if (effectiveSiteId === null) return;
    setSamplingBusy(true);
    setDpiaError(null);
    setDpiaMessage(null);
    try {
      const { data } = await patternsApi.putSampling(effectiveSiteId, next);
      setSampling(data);
      setDpiaMessage(next ? '30-day scalar calibration sampling enabled.' : 'Calibration sampling turned off and stored samples purged.');
      onChanged();
    } catch (err) {
      setDpiaError(extractError(err, 'Could not update calibration sampling.'));
    } finally {
      setSamplingBusy(false);
    }
  };

  const handleUploadDpia = async () => {
    if (effectiveSiteId === null || !dpiaFile) return;
    if (dpiaFile.size > 10 * 1024 * 1024) {
      setDpiaError('The DPIA document must be 10 MB or smaller.');
      return;
    }
    setDpiaBusy(true);
    setDpiaError(null);
    setDpiaMessage(null);
    try {
      await patternsApi.uploadDpia(effectiveSiteId, dpiaFile);
      setDpiaFile(null);
      await loadSampling(effectiveSiteId);
      setDpiaMessage('Site DPIA PDF uploaded and recorded in the audit chain.');
      onChanged();
    } catch (err) {
      setDpiaError(extractError(err, 'Could not upload DPIA PDF.'));
    } finally {
      setDpiaBusy(false);
    }
  };

  const handleDownloadDpia = async () => {
    if (effectiveSiteId === null) return;
    setDpiaBusy(true);
    setDpiaError(null);
    try {
      const { data } = await patternsApi.downloadDpia(effectiveSiteId);
      const url = URL.createObjectURL(data);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = `dpia-site-${effectiveSiteId}.pdf`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setDpiaError(extractError(err, 'Could not download DPIA PDF.'));
    } finally {
      setDpiaBusy(false);
    }
  };

  const handlePropose = async () => {
    if (effectiveSiteId === null) return;
    setCalBusyId('propose');
    setCalError(null);
    setCalMessage(null);
    try {
      const { data } = await patternsApi.proposeCalibration({
        site_id: effectiveSiteId,
        pattern: proposePattern,
        use_samples: proposeUseSamples,
      });
      await loadCalibration();
      setCalMessage(`Proposed ${data.kind} calibration for ${data.label} (N=${data.n_events}).`);
      onChanged();
    } catch (err) {
      setCalError(extractError(err, 'Not enough labeled events to propose a calibration yet.'));
    } finally {
      setCalBusyId(null);
    }
  };

  const handleCalibrationAction = async (id: number, action: 'approve' | 'reject' | 'rollback') => {
    setCalBusyId(id);
    setCalError(null);
    setCalMessage(null);
    try {
      if (action === 'approve') await patternsApi.approveCalibration(id);
      else if (action === 'reject') await patternsApi.rejectCalibration(id);
      else await patternsApi.rollbackCalibration(id);
      await loadCalibration();
      if (effectiveSiteId !== null) await loadSampling(effectiveSiteId);
      setCalMessage(
        action === 'approve'
          ? 'Calibration approved and activated.'
          : action === 'reject'
            ? 'Proposed calibration rejected.'
            : 'Calibration rolled back to documented priors.',
      );
      onChanged();
    } catch (err) {
      setCalError(extractError(err, `Could not ${action} calibration.`));
    } finally {
      setCalBusyId(null);
    }
  };

  const siteCalibrations = useMemo(
    () =>
      (calibration?.calibrations ?? []).filter(
        (c) => effectiveSiteId === null || c.site_id === effectiveSiteId,
      ),
    [calibration, effectiveSiteId],
  );

  return (
    <div className="space-y-6">
      {/* Site Selector */}
      {sites.length > 0 ? (
        <div className="glass-card flex flex-wrap items-center justify-between gap-3 p-4">
          <div className="flex items-center gap-3">
            <label htmlFor="ew-site-select" className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Site
            </label>
            <select
              id="ew-site-select"
              value={effectiveSiteId ?? ''}
              onChange={(e) => {
                setSopMessage(null);
                setDpiaMessage(null);
                setSop(null);
                setSelectedSiteId(Number(e.target.value));
              }}
              className="input-field w-auto py-1.5 text-sm"
            >
              {sites.map((site) => (
                <option key={site.id} value={site.id}>
                  {site.label}
                </option>
              ))}
            </select>
          </div>
          {sop && (
            <span className="text-xs text-slate-400">
              SOP version <strong className="text-slate-200">v{sop.version}</strong>
            </span>
          )}
        </div>
      ) : (
        <div className="glass-card p-5 text-sm text-slate-300" data-testid="no-site-configured">
          Configure your site location in People or Settings to manage site playbooks, DPIA uploads, and calibration.
        </div>
      )}

      {/* 1. Stage SOP Playbooks */}
      {effectiveSiteId !== null && (
        <section aria-labelledby="ew-sop-heading" className="glass-card p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
            <div>
              <h2 id="ew-sop-heading" className="flex items-center gap-2 text-base font-bold text-slate-100">
                <FileText className="h-4 w-4 text-horizon-400" aria-hidden="true" />
                Site Stage Playbooks (SOPs)
              </h2>
              <p className="mt-0.5 text-xs text-slate-400">
                Plain-text instructions shown on every event card and notification for this site (max {SOP_MAX_BYTES} bytes per stage).
              </p>
            </div>
            {isManager && sop && (
              <button
                type="button"
                disabled={sopSaving || sopOverLimitStage !== null}
                onClick={() => void handleSaveSop()}
                className="btn-primary inline-flex items-center gap-1.5 px-3.5 py-2 text-xs"
              >
                {sopSaving ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" /> : <Save className="h-3.5 w-3.5" aria-hidden="true" />}
                Save site SOPs
              </button>
            )}
          </div>

          {sopError && (
            <p role="alert" className="text-xs text-red-400">
              {sopError}
            </p>
          )}
          {sopMessage && (
            <p role="status" className="text-xs text-emerald-300">
              {sopMessage}
            </p>
          )}

          {!sop ? (
            <div className="flex items-center gap-2 py-6 text-xs text-slate-400">
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              <span>Loading site playbooks…</span>
            </div>
          ) : (
            <div className="space-y-3">
              {PATTERN_STAGES.map((stage) => {
                const draftText = sopDraft[stage] ?? DEFAULT_SOPS[stage];
                const bytes = utf8Bytes(draftText);
                const overLimit = bytes > SOP_MAX_BYTES;
                const inputId = `ew-sop-${stage}`;

                return (
                  <div
                    key={stage}
                    className="rounded-xl border border-slate-800 bg-slate-900/45 p-3.5 space-y-2"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <label htmlFor={isManager ? inputId : undefined} className="flex items-center gap-2">
                        <StageBadge stage={stage} size="xs" />
                        <span className="text-xs font-semibold text-slate-200">
                          {STAGE_PRESENTATION[stage].label} playbook
                        </span>
                      </label>
                      {isManager && (
                        <div className="flex items-center gap-3 text-[11px]">
                          <span className={cn('font-mono', overLimit ? 'text-red-400 font-semibold' : 'text-slate-400')}>
                            {bytes}/{SOP_MAX_BYTES} bytes
                          </span>
                          <button
                            type="button"
                            onClick={() =>
                              setSopDraft((prev) => ({ ...prev, [stage]: DEFAULT_SOPS[stage] }))
                            }
                            className="text-slate-400 hover:text-slate-200 underline-offset-2 hover:underline"
                          >
                            Reset to default
                          </button>
                        </div>
                      )}
                    </div>

                    {isManager ? (
                      <textarea
                        id={inputId}
                        rows={2}
                        value={draftText}
                        onChange={(e) =>
                          setSopDraft((prev) => ({ ...prev, [stage]: e.target.value }))
                        }
                        className="input-field py-2 text-xs"
                      />
                    ) : (
                      <p className="whitespace-pre-line text-sm text-slate-200">{draftText}</p>
                    )}

                    {/* Preview of permanent non-editable footer */}
                    <p className="border-t border-slate-800 pt-2 text-[11px] text-amber-200/85">
                      Permanent footer (non-editable): <strong>{sop.footer || SOP_FOOTER}</strong>
                    </p>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      )}

      {!isManager ? (
        <div className="glass-card p-5 text-xs text-slate-400" data-testid="viewer-governance-note">
          Calibration statistics, 30-day scalar sampling, and DPIA documents are visible to owners and administrators.
        </div>
      ) : (
        <>
          {/* 2. DPIA & 30-Day Scalar Calibration Sampling */}
          {effectiveSiteId !== null && (
            <section aria-labelledby="ew-dpia-heading" className="glass-card p-5 space-y-4">
              <div className="border-b border-slate-800 pb-3">
                <h2 id="ew-dpia-heading" className="text-base font-bold text-slate-100">
                  Data Protection Impact Assessment (DPIA) &amp; 30-Day Scalar Sampling
                </h2>
                <p className="mt-0.5 text-xs text-slate-400">
                  Manage signed site DPIA documentation (PDF, max 10 MB) and opt-in non-alert scalar sampling for site calibration.
                </p>
              </div>

              {dpiaError && (
                <p role="alert" className="text-xs text-red-400">
                  {dpiaError}
                </p>
              )}
              {dpiaMessage && (
                <p role="status" className="text-xs text-emerald-300">
                  {dpiaMessage}
                </p>
              )}

              <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                {/* DPIA Upload / Download Card */}
                <div className="rounded-xl border border-slate-800 bg-slate-900/45 p-4 space-y-3" data-testid="dpia-card">
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="text-sm font-semibold text-slate-100">Site DPIA Document (PDF)</h3>
                    <span
                      className={cn(
                        'rounded-full border px-2 py-0.5 text-[10px] font-semibold',
                        sampling?.dpia_on_file
                          ? 'border-emerald-400/35 bg-emerald-500/15 text-emerald-200'
                          : sampling?.dpia_required
                            ? 'border-amber-400/35 bg-amber-500/15 text-amber-200'
                            : 'border-slate-600 bg-slate-800 text-slate-300',
                      )}
                    >
                      {sampling?.dpia_on_file
                        ? 'On file'
                        : sampling?.dpia_required
                          ? 'Required (EU/EEA/UK)'
                          : 'Optional'}
                    </span>
                  </div>

                  {sampling?.dpia ? (
                    <div className="space-y-1 text-xs text-slate-300">
                      <p>
                        Uploaded: <strong className="text-slate-100">{formatShortDate(sampling.dpia.uploaded_at)}</strong> ({Math.max(1, Math.round(sampling.dpia.size / 1024))} KB)
                      </p>
                      <p className="break-all font-mono text-[11px] text-slate-400">
                        SHA-256: {sampling.dpia.sha256}
                      </p>
                      <button
                        type="button"
                        disabled={dpiaBusy}
                        onClick={() => void handleDownloadDpia()}
                        className="btn-secondary mt-2 inline-flex items-center gap-1.5 px-3 py-1.5 text-xs"
                      >
                        <Download className="h-3.5 w-3.5" aria-hidden="true" />
                        Download DPIA PDF
                      </button>
                    </div>
                  ) : (
                    <p className="text-xs text-slate-400">No DPIA PDF uploaded for this site yet.</p>
                  )}

                  <div className="border-t border-slate-800 pt-3 space-y-2">
                    <label htmlFor="ew-dpia-file" className="block text-xs font-medium text-slate-300">
                      Upload new DPIA PDF (owner only, ≤ 10 MB)
                    </label>
                    <input
                      id="ew-dpia-file"
                      type="file"
                      accept="application/pdf,.pdf"
                      disabled={!isOwner || dpiaBusy}
                      onChange={(e) => setDpiaFile(e.target.files?.[0] ?? null)}
                      className="block w-full text-xs text-slate-300 file:mr-3 file:rounded-md file:border-0 file:bg-slate-800 file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-slate-200 disabled:cursor-not-allowed disabled:opacity-50"
                    />
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        disabled={!isOwner || !dpiaFile || dpiaBusy}
                        onClick={() => void handleUploadDpia()}
                        className="btn-primary inline-flex items-center gap-1.5 px-3 py-1.5 text-xs"
                      >
                        {!isOwner ? <Lock className="h-3.5 w-3.5" aria-hidden="true" /> : <Upload className="h-3.5 w-3.5" aria-hidden="true" />}
                        Upload DPIA PDF
                      </button>
                      {!isOwner && (
                        <span className="text-xs text-amber-200" data-testid="dpia-owner-only">
                          Only a tenant owner can upload a site DPIA document.
                        </span>
                      )}
                    </div>
                  </div>
                </div>

                {/* 30-Day Scalar Sampling Card */}
                <div className="rounded-xl border border-slate-800 bg-slate-900/45 p-4 space-y-3" data-testid="sampling-card">
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <label htmlFor="ew-sampling-toggle" className="block cursor-pointer text-sm font-semibold text-slate-100">
                        30-day scalar calibration sampling
                      </label>
                      <p className="mt-0.5 text-xs text-slate-400">
                        Samples derived movement scalars only (zero images, zero keypoints, zero identities) from random non-alert windows as presumed negatives.
                      </p>
                    </div>
                    <input
                      id="ew-sampling-toggle"
                      type="checkbox"
                      checked={Boolean(sampling?.sampling_opt_in)}
                      disabled={samplingBusy || Boolean(sampling?.dpia_required && !sampling?.dpia_on_file && !sampling?.sampling_opt_in)}
                      onChange={(e) => void handleToggleSampling(e.target.checked)}
                      className="mt-1 h-4 w-4 rounded border-slate-600 bg-slate-800 text-horizon-500 disabled:cursor-not-allowed disabled:opacity-40"
                    />
                  </div>

                  {sampling && (
                    <dl className="grid grid-cols-2 gap-2 rounded-lg bg-slate-950/50 p-2.5 text-xs">
                      <div>
                        <dt className="text-slate-400">Samples stored</dt>
                        <dd className="font-mono font-semibold text-slate-100">{sampling.samples_stored}</dd>
                      </div>
                      <div>
                        <dt className="text-slate-400">Retention cap</dt>
                        <dd className="font-mono font-semibold text-slate-100">{sampling.max_age_days} days</dd>
                      </div>
                    </dl>
                  )}

                  {sampling?.dpia_required && !sampling.dpia_on_file && (
                    <p className="text-xs text-amber-300">
                      Upload a site DPIA PDF before turning on calibration sampling in the EU/EEA/UK.
                    </p>
                  )}

                  {sampling?.policy_text && (
                    <p className="rounded-lg border border-sky-400/25 bg-sky-500/10 p-2.5 text-xs text-sky-100">
                      {sampling.policy_text}
                    </p>
                  )}
                </div>
              </div>
            </section>
          )}

          {/* 3. Site Calibration & Per-Camera Fairness */}
          <section aria-labelledby="ew-calibration-heading" className="glass-card p-5 space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
              <div>
                <h2 id="ew-calibration-heading" className="text-base font-bold text-slate-100">
                  Site Calibration &amp; Per-Camera Fairness Diagnostics
                </h2>
                <p className="mt-0.5 text-xs text-slate-400">
                  Refit pattern thresholds from operator feedback (Platt scaling at N ≥ {calibration?.requirements.min_events ?? 30} with ≥ {calibration?.requirements.min_positives ?? 10} confirmed; full refit at ≥ {calibration?.requirements.full_min_positives ?? 100} confirmed and ≥ {calibration?.requirements.full_min_negatives ?? 300} negatives).
                </p>
              </div>
              {calibration?.last_refit_at && (
                <span className="text-xs text-slate-400">
                  Last activated: <strong className="text-slate-200">{formatShortDate(calibration.last_refit_at)}</strong>
                </span>
              )}
            </div>

            {calError && (
              <p role="alert" className="text-xs text-red-400">
                {calError}
              </p>
            )}
            {calMessage && (
              <p role="status" className="text-xs text-emerald-300">
                {calMessage}
              </p>
            )}

            {!calibration && !calError ? (
              <div className="flex items-center gap-2 py-6 text-xs text-slate-400">
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                <span>Loading calibration statistics…</span>
              </div>
            ) : calibration ? (
              <div className="space-y-5">
                {/* Statistical boundary notes */}
                {calibration.notes.length > 0 && (
                  <ul className="space-y-1 rounded-lg border border-slate-800 bg-slate-900/40 p-3 text-xs text-slate-300">
                    {calibration.notes.map((note) => (
                      <li key={note}>• {note}</li>
                    ))}
                  </ul>
                )}

                {/* Per-Camera 7-Day Precision & Poisson Fairness Table */}
                <div className="overflow-x-auto rounded-xl border border-slate-800">
                  <table className="w-full border-collapse text-left text-xs">
                    <caption className="bg-slate-900/70 px-4 py-2.5 text-left text-xs font-semibold text-slate-200">
                      7-day per-camera precision, false alerts per camera-day, and Poisson rate fairness (welfare checks excluded from alert counts)
                    </caption>
                    <thead className="border-b border-slate-800 bg-slate-900/90 text-[11px] uppercase tracking-wider text-slate-400">
                      <tr>
                        <th scope="col" className="px-4 py-2.5">Camera</th>
                        <th scope="col" className="px-4 py-2.5">Alert counts (7d)</th>
                        <th scope="col" className="px-4 py-2.5">Labeled (N)</th>
                        <th scope="col" className="px-4 py-2.5">Confirmed precision</th>
                        <th scope="col" className="px-4 py-2.5">False alerts / camera-day</th>
                        <th scope="col" className="px-4 py-2.5">Fairness &amp; diagnostics</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/80">
                      {calibration.cameras.length === 0 ? (
                        <tr>
                          <td colSpan={6} className="px-4 py-4 text-center text-slate-400">
                            No camera statistics recorded in the last 7 days.
                          </td>
                        </tr>
                      ) : (
                        calibration.cameras.map((cam) => (
                          <tr key={cam.camera_id} className="bg-slate-950/30">
                            <th scope="row" className="px-4 py-2.5 font-semibold text-slate-100">
                              {cam.camera_name}
                            </th>
                            <td className="px-4 py-2.5 font-mono text-slate-200">{cam.alert_events_7d}</td>
                            <td className="px-4 py-2.5 font-mono text-slate-200">{cam.n_labeled}</td>
                            <td className="px-4 py-2.5 font-mono text-slate-200">
                              {cam.precision === null ? '—' : cam.precision.toFixed(2)}
                            </td>
                            <td className="px-4 py-2.5 font-mono text-slate-200">
                              {cam.false_alerts_per_camera_day === null
                                ? '—'
                                : cam.false_alerts_per_camera_day.toFixed(2)}
                            </td>
                            <td className="px-4 py-2.5">
                              <div className="flex flex-wrap gap-1.5">
                                {cam.fairness?.flag ? (
                                  <span
                                    className="inline-flex items-center gap-1 rounded-full border border-amber-400/40 bg-amber-500/15 px-2 py-0.5 text-[11px] font-semibold text-amber-200"
                                    data-testid={`fairness-flag-${cam.camera_id}`}
                                  >
                                    <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                                    Rate deviation (z={cam.fairness.z ?? 0}, p={cam.fairness.p ?? 0})
                                  </span>
                                ) : cam.fairness?.eligible ? (
                                  <span className="rounded-full border border-emerald-400/30 bg-emerald-500/10 px-2 py-0.5 text-[11px] text-emerald-200">
                                    Within site rate
                                  </span>
                                ) : (
                                  <span className="text-[11px] text-slate-400">
                                    {cam.fairness ? `${cam.fairness.exposure_hours}h exposure (< 24h)` : 'Insufficient exposure'}
                                  </span>
                                )}
                                {cam.noisy_camera_suggestion && (
                                  <span
                                    className="inline-flex items-center gap-1 rounded-full border border-orange-400/40 bg-orange-500/15 px-2 py-0.5 text-[11px] font-semibold text-orange-200"
                                    data-testid={`noisy-camera-${cam.camera_id}`}
                                  >
                                    Noisy camera — check angle, sensitivity, or exclusion zones
                                  </span>
                                )}
                              </div>
                            </td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>

                {/* Propose Calibration Form */}
                {effectiveSiteId !== null && (
                  <div className="flex flex-wrap items-end gap-3 rounded-xl border border-slate-800 bg-slate-900/45 p-4">
                    <div>
                      <label htmlFor="ew-propose-pattern" className="mb-1 block text-xs font-medium text-slate-300">
                        Pattern to calibrate
                      </label>
                      <select
                        id="ew-propose-pattern"
                        value={proposePattern}
                        onChange={(e) => setProposePattern(e.target.value)}
                        className="input-field w-auto py-1.5 text-xs"
                      >
                        {PATTERN_KEYS.map((key) => (
                          <option key={key} value={key}>
                            {PATTERN_CATALOG[key].label}
                          </option>
                        ))}
                      </select>
                    </div>

                    <label
                      htmlFor="ew-propose-samples"
                      className="flex cursor-pointer items-center gap-2 pb-1.5 text-xs text-slate-300"
                    >
                      <input
                        id="ew-propose-samples"
                        type="checkbox"
                        checked={proposeUseSamples}
                        onChange={(e) => setProposeUseSamples(e.target.checked)}
                        className="h-4 w-4 rounded border-slate-600 bg-slate-800 text-horizon-500"
                      />
                      <span>Include sampled non-alert moments</span>
                    </label>

                    <button
                      type="button"
                      disabled={calBusyId !== null}
                      onClick={() => void handlePropose()}
                      className="btn-primary px-3.5 py-2 text-xs"
                    >
                      {calBusyId === 'propose' ? 'Proposing…' : 'Propose calibration'}
                    </button>
                  </div>
                )}

                {/* Calibrations List & Owner Approval Controls */}
                <div className="space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="section-label">Calibration history &amp; approvals</h3>
                    {!isOwner && (
                      <span className="text-xs text-amber-200" data-testid="calibration-owner-only">
                        Only a tenant owner can approve, reject, or roll back a calibration.
                      </span>
                    )}
                  </div>

                  {siteCalibrations.length === 0 ? (
                    <p className="text-xs text-slate-400">
                      No calibrations proposed for this site yet.
                    </p>
                  ) : (
                    siteCalibrations.map((row) => {
                      const showConfirmedBanner =
                        row.status === 'active' && row.current && row.n_events > 0;
                      const ratePercent = row.n_events > 0 ? (100 * row.n_pos) / row.n_events : 0;
                      const busy = calBusyId === row.id;

                      return (
                        <div
                          key={row.id}
                          className="rounded-xl border border-slate-800 bg-slate-900/45 p-3.5 space-y-2"
                          data-testid={`calibration-row-${row.id}`}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-3">
                            <div className="space-y-0.5">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="text-sm font-semibold text-slate-100">
                                  {row.label || patternDisplayLabel(row.pattern)}
                                </span>
                                <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[10px] uppercase text-slate-300">
                                  {row.kind}
                                </span>
                                <span
                                  className={cn(
                                    'rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase',
                                    row.status === 'active' && row.current
                                      ? 'border-emerald-400/35 bg-emerald-500/15 text-emerald-200'
                                      : row.status === 'proposed'
                                        ? 'border-horizon-400/40 bg-horizon-500/15 text-horizon-300'
                                        : 'border-slate-600 bg-slate-800 text-slate-400',
                                  )}
                                >
                                  {row.status === 'active' && !row.current ? 'stale' : row.status}
                                </span>
                                {row.self_approved && (
                                  <span className="rounded-full border border-amber-400/35 bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold text-amber-200">
                                    Self-approved
                                  </span>
                                )}
                              </div>
                              <p className="text-xs text-slate-400">
                                N={row.n_events} labeled events ({row.n_pos} confirmed, {row.n_neg} negative) · model{' '}
                                <span className="font-mono">{row.model}</span>
                              </p>
                            </div>

                            <div className="flex flex-wrap items-center gap-2">
                              {row.status === 'proposed' && (
                                <>
                                  <button
                                    type="button"
                                    disabled={!isOwner || busy}
                                    onClick={() => void handleCalibrationAction(row.id, 'approve')}
                                    className="btn-primary inline-flex items-center gap-1 px-3 py-1.5 text-xs"
                                  >
                                    {!isOwner ? <Lock className="h-3.5 w-3.5" aria-hidden="true" /> : <Check className="h-3.5 w-3.5" aria-hidden="true" />}
                                    Approve
                                  </button>
                                  <button
                                    type="button"
                                    disabled={!isOwner || busy}
                                    onClick={() => void handleCalibrationAction(row.id, 'reject')}
                                    className="btn-secondary inline-flex items-center gap-1 px-3 py-1.5 text-xs"
                                  >
                                    <XCircle className="h-3.5 w-3.5" aria-hidden="true" />
                                    Reject
                                  </button>
                                </>
                              )}
                              {row.status === 'active' && (
                                <button
                                  type="button"
                                  disabled={!isOwner || busy}
                                  onClick={() => void handleCalibrationAction(row.id, 'rollback')}
                                  className="btn-secondary inline-flex items-center gap-1 px-3 py-1.5 text-xs"
                                >
                                  {!isOwner ? <Lock className="h-3.5 w-3.5" aria-hidden="true" /> : <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />}
                                  Roll back
                                </button>
                              )}
                            </div>
                          </div>

                          {showConfirmedBanner && (
                            <p
                              className="rounded-lg border border-teal-400/30 bg-teal-500/10 px-3 py-1.5 text-xs text-teal-200"
                              data-testid={`calibration-confirmed-banner-${row.id}`}
                            >
                              {formatConfirmedRateBanner(ratePercent, row.n_events, row.activated_at)}
                            </p>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
              </div>
            ) : null}
          </section>
        </>
      )}
    </div>
  );
}
