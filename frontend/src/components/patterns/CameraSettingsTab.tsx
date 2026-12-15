import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, CheckCircle2, EyeOff, Info, Layers, Loader2, Lock } from 'lucide-react';
import { cn } from '@/lib/utils';
import {
  patterns as patternsApi,
  type PatternCameraSettingsResponse,
  type PatternSettingsUpdateBody,
  type PatternStatusCamera,
} from '@/lib/api';
import {
  PATTERN_CATALOG,
  PATTERN_KEYS,
  SENSITIVITY_OPTIONS,
  WEAPON_CLASS_OPTIONS,
  type PatternSensitivity,
} from '@/lib/patterns';
import StageBadge from './StageBadge';

function extractApiError(err: unknown): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (detail && typeof detail === 'object' && 'reason' in detail && typeof (detail as { reason?: unknown }).reason === 'string') {
    return (detail as { reason: string }).reason;
  }
  return 'Could not update camera settings.';
}

export default function CameraSettingsTab({
  cameras,
  role,
  onChanged,
}: {
  cameras: PatternStatusCamera[];
  role: string;
  onChanged: () => void;
}) {
  const isOwner = role === 'owner';
  const isManager = role === 'owner' || role === 'admin';

  const [selectedCameraId, setSelectedCameraId] = useState<number | null>(() =>
    cameras.length > 0 ? cameras[0].camera_id : null,
  );
  const effectiveCameraId = selectedCameraId ?? (cameras.length > 0 ? cameras[0].camera_id : null);
  const [settings, setSettings] = useState<PatternCameraSettingsResponse | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    if (!isManager || effectiveCameraId === null) return;
    let active = true;
    patternsApi
      .getCameraSettings(effectiveCameraId)
      .then(({ data }) => {
        if (!active) return;
        setSettings(data);
        setError(null);
      })
      .catch((err) => {
        if (active) setError(extractApiError(err));
      });
    return () => {
      active = false;
    };
  }, [isManager, effectiveCameraId]);

  const applyUpdate = async (patch: PatternSettingsUpdateBody, note?: string) => {
    if (!settings) return;
    setSaving(true);
    setError(null);
    setMessage(null);
    try {
      const { data } = await patternsApi.putCameraSettings(settings.camera_id, patch);
      setSettings(data);
      setMessage(note ?? 'Camera settings updated.');
      onChanged();
    } catch (err) {
      setError(extractApiError(err));
    } finally {
      setSaving(false);
    }
  };

  const handleAcknowledgeNotice = async () => {
    if (!settings?.notice) return;
    setSaving(true);
    setError(null);
    setMessage(null);
    try {
      const { data } = await patternsApi.acknowledgeNotice(settings.camera_id, settings.notice.version);
      setSettings(data);
      setMessage('Employee-monitoring notice acknowledged.');
      onChanged();
    } catch (err) {
      setError(extractApiError(err));
    } finally {
      setSaving(false);
    }
  };

  if (!isManager) {
    return (
      <div className="glass-card p-6" data-testid="viewer-camera-settings-note">
        <p className="text-sm text-slate-300">
          Camera settings and policy controls are managed by owners and administrators.
        </p>
      </div>
    );
  }

  if (cameras.length === 0) {
    return (
      <div className="glass-card p-8 text-center text-sm text-slate-400">
        No cameras configured yet. Add a camera in Settings first.
      </div>
    );
  }

  const runtimeCamera = cameras.find((c) => c.camera_id === effectiveCameraId) ?? null;

  return (
    <div className="space-y-4">
      {/* Camera Picker */}
      <div className="glass-card flex flex-wrap items-center justify-between gap-3 p-4">
        <div className="flex items-center gap-3">
          <label htmlFor="ew-settings-camera" className="text-xs font-semibold uppercase tracking-wider text-slate-400">
            Camera
          </label>
          <select
            id="ew-settings-camera"
            value={effectiveCameraId ?? ''}
            onChange={(e) => {
              setMessage(null);
              setError(null);
              setSettings(null);
              setSelectedCameraId(Number(e.target.value));
            }}
            className="input-field w-auto py-1.5 text-sm"
          >
            {cameras.map((cam) => (
              <option key={cam.camera_id} value={cam.camera_id}>
                {cam.name ?? `Camera ${cam.camera_id}`}
              </option>
            ))}
          </select>
        </div>

        {effectiveCameraId !== null && (
          <Link
            to={`/cameras/${effectiveCameraId}/profiles`}
            className="btn-secondary inline-flex items-center gap-1.5 px-3 py-1.5 text-xs"
          >
            <Layers className="h-3.5 w-3.5" aria-hidden="true" />
            Manage exclusion &amp; dwell zones
          </Link>
        )}
      </div>

      {error && (
        <div role="alert" className="rounded-xl border border-red-500/30 bg-red-500/10 p-3.5 text-sm text-red-200">
          {error}
        </div>
      )}
      {message && (
        <div role="status" className="rounded-xl border border-emerald-400/30 bg-emerald-500/10 p-3.5 text-sm text-emerald-200">
          {message}
        </div>
      )}

      {!settings ? (
        <div className="glass-card flex items-center justify-center gap-2 p-10 text-sm text-slate-400">
          <Loader2 className="h-5 w-5 animate-spin" aria-hidden="true" />
          <span>Loading camera settings…</span>
        </div>
      ) : (
        <div className="space-y-4">
          {/* 7-Day Shadow Pilot Onboarding Recommendation */}
          {settings.shadow_pilot_suggested && (
            <div
              role="note"
              className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-indigo-400/35 bg-indigo-500/10 p-4"
              data-testid="shadow-pilot-banner"
            >
              <div className="flex items-start gap-3">
                <EyeOff className="mt-0.5 h-5 w-5 shrink-0 text-indigo-300" aria-hidden="true" />
                <div>
                  <p className="text-sm font-semibold text-indigo-100">
                    Recommended: start with a 7-day shadow mode pilot
                  </p>
                  <p className="mt-0.5 text-xs text-indigo-200/85">
                    Shadow mode records events and clips for owner/admin review and calibration without creating live alerts or notifications.
                  </p>
                </div>
              </div>
              <button
                type="button"
                disabled={saving}
                onClick={() => void applyUpdate({ enabled: true, shadow: true }, '7-day shadow mode pilot enabled.')}
                className="btn-primary px-3.5 py-2 text-xs"
              >
                Start 7-day shadow pilot
              </button>
            </div>
          )}

          {/* EU/EEA/UK Art. 50 Transparency Notice Kit */}
          {settings.eu_notice_text && (
            <div
              role="note"
              className="rounded-xl border border-sky-400/30 bg-sky-500/10 p-4 space-y-1.5"
              data-testid="eu-notice-card"
            >
              <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-sky-200">
                <Info className="h-4 w-4 shrink-0" aria-hidden="true" />
                <span>EU / EEA / UK On-Site Transparency Notice Text</span>
              </div>
              <p className="text-xs leading-relaxed text-slate-200">{settings.eu_notice_text}</p>
              <p className="text-[11px] text-sky-200/80">
                DPIA status: {settings.dpia_on_file ? 'Uploaded on file' : 'Required before enabling patterns on this site'}
              </p>
            </div>
          )}

          {/* Employee-Monitoring Notice Gate (Strict Owner Ack) */}
          {settings.notice_required && settings.notice && (
            <div
              className="rounded-xl border border-amber-400/35 bg-amber-500/10 p-4 space-y-3"
              data-testid="employee-notice-card"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="flex items-center gap-1.5 text-sm font-semibold text-amber-100">
                  <AlertTriangle className="h-4 w-4 text-amber-300" aria-hidden="true" />
                  Employee-Monitoring Written Notice Checkpoint (v{settings.notice.version})
                </span>
                {settings.notice_acknowledged ? (
                  <span className="inline-flex items-center gap-1 rounded-full border border-emerald-400/35 bg-emerald-500/15 px-2.5 py-0.5 text-xs font-semibold text-emerald-200">
                    <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                    Acknowledged
                  </span>
                ) : (
                  <span className="rounded-full border border-amber-400/40 bg-amber-500/20 px-2.5 py-0.5 text-xs font-semibold text-amber-200">
                    Pending owner acknowledgement
                  </span>
                )}
              </div>
              <p className="text-xs leading-relaxed text-slate-200">{settings.notice.text}</p>
              {settings.notice.cite && (
                <p className="text-[11px] font-mono text-amber-200/85">{settings.notice.cite}</p>
              )}
              {!settings.notice_acknowledged && (
                <div className="flex flex-wrap items-center gap-3 pt-1">
                  <button
                    type="button"
                    disabled={!isOwner || saving}
                    onClick={() => void handleAcknowledgeNotice()}
                    className="btn-primary inline-flex items-center gap-1.5 px-3.5 py-2 text-xs"
                  >
                    {!isOwner && <Lock className="h-3.5 w-3.5" aria-hidden="true" />}
                    Acknowledge employee-monitoring notice
                  </button>
                  {!isOwner && (
                    <span className="text-xs text-amber-200" data-testid="notice-owner-only">
                      Only a tenant owner can acknowledge the employee-monitoring notice.
                    </span>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Core Camera Controls */}
          <div className="glass-card p-5 space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
              <div>
                <h2 className="text-base font-bold text-slate-100">{settings.camera_name}</h2>
                <p className="text-xs text-slate-400">
                  Jurisdiction: <span className="font-mono">{settings.jurisdiction}</span> · Effective state:{' '}
                  <strong className={settings.effective.enabled ? 'text-emerald-300' : 'text-slate-400'}>
                    {settings.effective.enabled ? 'Active' : 'Inactive'}
                  </strong>
                </p>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
              <label
                htmlFor="ew-cam-enabled"
                className="flex cursor-pointer items-start justify-between gap-3 rounded-lg border border-slate-700/70 bg-slate-900/50 p-3.5"
              >
                <div>
                  <span className="block text-sm font-semibold text-slate-100">Enable Early Warning</span>
                  <span className="text-xs text-slate-400">Evaluate enabled patterns on this camera</span>
                </div>
                <input
                  id="ew-cam-enabled"
                  type="checkbox"
                  checked={settings.owner.enabled}
                  disabled={saving}
                  onChange={(e) => void applyUpdate({ enabled: e.target.checked })}
                  className="mt-1 h-4 w-4 rounded border-slate-600 bg-slate-800 text-horizon-500"
                />
              </label>

              <label
                htmlFor="ew-cam-shadow"
                className="flex cursor-pointer items-start justify-between gap-3 rounded-lg border border-slate-700/70 bg-slate-900/50 p-3.5"
              >
                <div>
                  <span className="block text-sm font-semibold text-slate-100">7-day shadow mode</span>
                  <span className="text-xs text-slate-400">Record events silently without live notifications</span>
                </div>
                <input
                  id="ew-cam-shadow"
                  type="checkbox"
                  checked={settings.owner.shadow}
                  disabled={saving}
                  onChange={(e) => void applyUpdate({ shadow: e.target.checked })}
                  className="mt-1 h-4 w-4 rounded border-slate-600 bg-slate-800 text-horizon-500"
                />
              </label>

              <label
                htmlFor="ew-cam-venue-crowd"
                className="flex cursor-pointer items-start justify-between gap-3 rounded-lg border border-slate-700/70 bg-slate-900/50 p-3.5"
              >
                <div>
                  <span className="block text-sm font-semibold text-slate-100">Venue crowd option</span>
                  <span className="text-xs text-slate-400">Permit multi-track crowd convergence checks</span>
                </div>
                <input
                  id="ew-cam-venue-crowd"
                  type="checkbox"
                  checked={settings.owner.venue_crowd}
                  disabled={saving}
                  onChange={(e) => void applyUpdate({ venue_crowd: e.target.checked })}
                  className="mt-1 h-4 w-4 rounded border-slate-600 bg-slate-800 text-horizon-500"
                />
              </label>
            </div>

            {/* Sensitivity Selector */}
            <div>
              <p className="section-label mb-2">Sensitivity</p>
              <div role="radiogroup" aria-label="Camera sensitivity" className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                {SENSITIVITY_OPTIONS.map((opt) => {
                  const selected = settings.owner.sensitivity === opt.value;
                  return (
                    <button
                      key={opt.value}
                      type="button"
                      role="radio"
                      aria-checked={selected}
                      disabled={saving}
                      onClick={() => void applyUpdate({ sensitivity: opt.value as PatternSensitivity })}
                      className={cn(
                        'flex flex-col items-start rounded-lg border p-3 text-left text-xs transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-horizon-400',
                        selected
                          ? 'border-horizon-400/60 bg-horizon-500/15 text-slate-100'
                          : 'border-slate-700/70 bg-slate-900/50 text-slate-300 hover:border-slate-600',
                      )}
                    >
                      <span className="font-semibold">{opt.label}</span>
                      <span className="text-[11px] text-slate-400">{opt.note}</span>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Per-Pattern Toggles */}
            <div>
              <h3 className="section-label mb-2.5">Observable physical patterns</h3>
              <div className="space-y-2">
                {PATTERN_KEYS.map((key) => {
                  const spec = PATTERN_CATALOG[key];
                  const state = settings.patterns[key];
                  const runtimeState = runtimeCamera?.patterns?.[key];
                  const checkboxId = `ew-pattern-${key}`;
                  const checked = Boolean(state?.owner_on);
                  const enableable = Boolean(state?.enableable);
                  const lockoutReason = state?.reason ?? null;
                  const lowFps = Boolean(runtimeState?.inactive_low_fps);

                  return (
                    <div
                      key={key}
                      className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 bg-slate-900/45 px-3.5 py-3"
                    >
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <label
                            htmlFor={checkboxId}
                            className={cn(
                              'text-sm font-semibold',
                              enableable ? 'cursor-pointer text-slate-100' : 'text-slate-400',
                            )}
                          >
                            {state?.label ?? spec.label}
                          </label>
                          <StageBadge stage={spec.stage} size="xs" />
                          <span className="text-[11px] font-mono text-slate-400">min {spec.minFps} fps</span>
                          {state?.calibrated && (
                            <span className="rounded-full border border-teal-400/35 bg-teal-500/15 px-2 py-0.5 text-[10px] font-semibold text-teal-200">
                              Calibrated
                            </span>
                          )}
                          {state?.calibration_stale && (
                            <span className="rounded-full border border-amber-400/35 bg-amber-500/10 px-2 py-0.5 text-[10px] text-amber-200">
                              Calibration stale
                            </span>
                          )}
                          {lowFps && (
                            <span className="rounded-full border border-amber-400/35 bg-amber-500/15 px-2 py-0.5 text-[10px] text-amber-200">
                              Inactive (insufficient frame rate)
                            </span>
                          )}
                        </div>
                        {lockoutReason && (
                          <p className="text-xs text-amber-300" data-testid={`pattern-reason-${key}`}>
                            {lockoutReason}
                          </p>
                        )}
                      </div>

                      <input
                        id={checkboxId}
                        type="checkbox"
                        checked={checked}
                        disabled={saving || (!enableable && !checked)}
                        onChange={(e) =>
                          void applyUpdate({ patterns: { [key]: e.target.checked } })
                        }
                        className="h-4 w-4 rounded border-slate-600 bg-slate-800 text-horizon-500 disabled:cursor-not-allowed disabled:opacity-40"
                      />
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Weapon-like COCO Object Classes */}
            <div>
              <h3 className="section-label mb-1">Object classes for hand-proximity checks</h3>
              <p className="mb-2.5 text-xs text-slate-400">
                Controls which COCO object shapes can open the hand-proximity check for Knife-like object near hand.
              </p>
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                {WEAPON_CLASS_OPTIONS.map((opt) => {
                  const id = `ew-weapon-class-${opt.key}`;
                  const checked = Boolean(settings.owner.weapon_classes[opt.key]);
                  return (
                    <label
                      key={opt.key}
                      htmlFor={id}
                      className="flex cursor-pointer items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-900/45 px-3 py-2.5 text-xs text-slate-200"
                    >
                      <span>{opt.label}</span>
                      <input
                        id={id}
                        type="checkbox"
                        checked={checked}
                        disabled={saving}
                        onChange={(e) =>
                          void applyUpdate({ weapon_classes: { [opt.key]: e.target.checked } })
                        }
                        className="h-4 w-4 rounded border-slate-600 bg-slate-800 text-horizon-500"
                      />
                    </label>
                  );
                })}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
