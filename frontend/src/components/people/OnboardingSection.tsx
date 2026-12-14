import { useState, type FormEvent } from 'react';
import { CheckCircle2, Clock, Loader2, Lock, LockOpen, MapPin } from 'lucide-react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { useToast } from '@/components/ToastContext';
import { faces, type FaceAudience, type FaceCamera, type FaceOnboarding, type FaceSite, type FootageChangeRequest } from '@/lib/api';
import {
  AUDIENCE_OPTIONS,
  SITE_TYPES,
  WIDENING_AUDIENCES,
  approverHint,
  audienceLabel,
  errorMessage,
  formatWhen,
  type PeopleViewer,
} from './shared';

interface OnboardingSectionProps {
  onboarding: FaceOnboarding;
  viewer: PeopleViewer;
  ownerCount: number;
  onChanged: () => void;
}

function SiteForm({ site, canEdit, onSaved }: { site: FaceSite | null; canEdit: boolean; onSaved: () => void }) {
  const { addToast } = useToast();
  const [name, setName] = useState(site?.name ?? '');
  const [country, setCountry] = useState(site?.country ?? '');
  const [region, setRegion] = useState(site?.region ?? '');
  const [city, setCity] = useState(site?.city ?? '');
  const [siteType, setSiteType] = useState(site?.site_type ?? 'other');
  const [saving, setSaving] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setSaving(true);
    try {
      await faces.setSite({
        name: name.trim(),
        country: country.trim().toUpperCase(),
        region: region.trim() || null,
        city: city.trim() || null,
        site_type: siteType,
      });
      addToast('Site location saved', 'success');
      onSaved();
    } catch (err) {
      addToast(errorMessage(err, 'Could not save the site location'), 'error');
    } finally {
      setSaving(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-3" aria-label="Site location">
      <p className="text-xs text-slate-400">
        Biometric rules depend on where the cameras are. Sentinel uses the site location to decide which cameras may run
        face recognition.
      </p>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block text-sm text-slate-300">
          Site name
          <input className="input-field mt-1" value={name} onChange={(e) => setName(e.target.value)} required
            maxLength={120} disabled={!canEdit} />
        </label>
        <label className="block text-sm text-slate-300">
          Country (2-letter code)
          <input className="input-field mt-1 uppercase" value={country} onChange={(e) => setCountry(e.target.value)}
            required minLength={2} maxLength={2} placeholder="US" disabled={!canEdit} />
        </label>
        <label className="block text-sm text-slate-300">
          State or region code (optional)
          <input className="input-field mt-1 uppercase" value={region} onChange={(e) => setRegion(e.target.value)}
            maxLength={8} placeholder="IL" disabled={!canEdit} />
        </label>
        <label className="block text-sm text-slate-300">
          City (optional)
          <input className="input-field mt-1" value={city} onChange={(e) => setCity(e.target.value)} maxLength={64}
            disabled={!canEdit} />
        </label>
        <label className="block text-sm text-slate-300">
          Site type
          <select className="input-field mt-1" value={siteType} onChange={(e) => setSiteType(e.target.value)}
            disabled={!canEdit}>
            {SITE_TYPES.map((type) => (
              <option key={type.value} value={type.value}>{type.label}</option>
            ))}
          </select>
        </label>
      </div>
      {canEdit && (
        <button type="submit" className="btn-primary text-sm flex items-center gap-2" disabled={saving}>
          {saving && <Loader2 className="w-4 h-4 motion-safe:animate-spin" aria-hidden="true" />}
          Save site location
        </button>
      )}
    </form>
  );
}

function PolicyPanel({ onboarding, canEdit, onChanged }: { onboarding: FaceOnboarding; canEdit: boolean; onChanged: () => void }) {
  const { addToast } = useToast();
  const [busy, setBusy] = useState(false);
  const { policy } = onboarding;

  const acknowledge = async () => {
    setBusy(true);
    try {
      await faces.acknowledge(policy.hash);
      addToast('Biometric policy acknowledged', 'success');
      onChanged();
    } catch (err) {
      addToast(errorMessage(err, 'Could not record the acknowledgement'), 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3">
      <div
        className="rounded-lg border border-slate-700 bg-slate-900/50 p-3 text-sm text-slate-300 whitespace-pre-wrap max-h-64 overflow-y-auto"
        tabIndex={0}
        role="region"
        aria-label={`Biometric policy, version ${policy.version}`}
        data-testid="policy-text"
      >
        {policy.text}
      </div>
      {policy.acknowledged ? (
        <p className="text-sm text-emerald-300 flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4" aria-hidden="true" />
          Acknowledged {formatWhen(policy.acknowledged_at)} (version {policy.version}).
        </p>
      ) : canEdit ? (
        <button type="button" className="btn-primary text-sm flex items-center gap-2" onClick={acknowledge} disabled={busy}>
          {busy && <Loader2 className="w-4 h-4 motion-safe:animate-spin" aria-hidden="true" />}
          I acknowledge
        </button>
      ) : (
        <p className="text-sm text-slate-400">Not acknowledged yet. An owner must acknowledge this policy.</p>
      )}
    </div>
  );
}

function pendingFor(cameraId: number, requests: FootageChangeRequest[]): FootageChangeRequest[] {
  return requests.filter(
    (request) => request.status === 'pending' && request.action.startsWith('faces.camera.')
      && request.params.camera_id === cameraId,
  );
}

function CameraRow({
  camera,
  pending,
  canEdit,
  ownerCount,
  onUpdate,
}: {
  camera: FaceCamera;
  pending: FootageChangeRequest[];
  canEdit: boolean;
  ownerCount: number;
  onUpdate: (camera: FaceCamera, change: { audience?: FaceAudience; face_recognition_enabled?: boolean }) => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const pendingAudience = pending.find((r) => r.action === 'faces.camera.audience');
  const pendingEnable = pending.find((r) => r.action === 'faces.camera.enable');

  const run = async (change: { audience?: FaceAudience; face_recognition_enabled?: boolean }) => {
    setBusy(true);
    try {
      await onUpdate(camera, change);
    } finally {
      setBusy(false);
    }
  };

  return (
    <tr className="border-t border-slate-800 align-top" data-testid={`face-camera-${camera.id}`}>
      <th scope="row" className="py-3 pr-3 text-left font-medium text-slate-200">{camera.name}</th>
      <td className="py-3 pr-3">
        <label className="sr-only" htmlFor={`audience-${camera.id}`}>Audience for {camera.name}</label>
        <select
          id={`audience-${camera.id}`}
          className="input-field py-1.5"
          value={camera.audience ?? ''}
          disabled={!canEdit || busy}
          onChange={(e) => void run({ audience: e.target.value as FaceAudience })}
        >
          {!camera.audience && <option value="" disabled>Choose who this camera sees</option>}
          {AUDIENCE_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}{WIDENING_AUDIENCES.has(option.value) ? ' (needs approval)' : ''}
            </option>
          ))}
        </select>
      </td>
      <td className="py-3 pr-3">
        <label className="inline-flex items-center gap-2 text-sm text-slate-300">
          <input
            type="checkbox"
            role="switch"
            aria-checked={camera.face_recognition_enabled}
            checked={camera.face_recognition_enabled}
            disabled={!canEdit || busy}
            onChange={(e) => void run({ face_recognition_enabled: e.target.checked })}
            className="h-4 w-4 accent-amber-500"
          />
          <span>
            <span className="sr-only">Face recognition on {camera.name}: </span>
            {camera.face_recognition_enabled ? 'On' : 'Off'}
          </span>
        </label>
      </td>
      <td className="py-3 pr-3 text-xs">
        <p className="flex items-center gap-1 text-slate-200">
          {camera.gate.open ? (
            <LockOpen className="w-3.5 h-3.5 text-emerald-400" aria-hidden="true" />
          ) : (
            <Lock className="w-3.5 h-3.5 text-amber-400" aria-hidden="true" />
          )}
          {camera.gate.open ? 'Allowed' : 'Blocked'}
        </p>
        {camera.gate.reason && <p className="text-slate-400 mt-0.5">{camera.gate.reason}</p>}
        {camera.gate.hint && <p className="text-slate-500 mt-0.5">Next step: {camera.gate.hint}</p>}
      </td>
      <td className="py-3 pr-3 text-xs">
        <p className="text-slate-200">{camera.auto_enroll.active ? 'Active' : 'Not active'}</p>
        {camera.auto_enroll.reason && <p className="text-slate-500 mt-0.5">{camera.auto_enroll.reason}</p>}
      </td>
      <td className="py-3 text-xs">
        {pending.length > 0 ? (
          <div className="space-y-1" data-testid="camera-pending">
            <Badge variant="medium" className="inline-flex items-center gap-1">
              <Clock className="w-3 h-3" aria-hidden="true" /> Awaiting approval
            </Badge>
            {pendingAudience && (
              <p className="text-slate-400">
                Audience change to {audienceLabel(String(pendingAudience.params.audience ?? ''))}
              </p>
            )}
            {pendingEnable && <p className="text-slate-400">Turning face recognition on</p>}
            <p className="text-slate-500">{approverHint(ownerCount)}</p>
          </div>
        ) : (
          <span className="text-slate-500">No pending changes</span>
        )}
      </td>
    </tr>
  );
}

export function OnboardingSection({ onboarding, viewer, ownerCount, onChanged }: OnboardingSectionProps) {
  const { addToast } = useToast();
  const canEdit = viewer.role === 'owner';
  const pending = onboarding.pending_requests;

  const updateCamera = async (
    camera: FaceCamera,
    change: { audience?: FaceAudience; face_recognition_enabled?: boolean },
  ) => {
    try {
      const { data } = await faces.updateCamera(camera.id, change);
      if (data.pending_requests.length > 0) {
        addToast(`Awaiting approval for ${camera.name}. ${approverHint(ownerCount)}`, 'info');
      } else {
        addToast(`${camera.name} updated`, 'success');
      }
      onChanged();
    } catch (err) {
      addToast(errorMessage(err, 'Could not update the camera'), 'error');
    }
  };

  return (
    <Card variant="glass">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <MapPin className="w-4 h-4 text-horizon-500" aria-hidden="true" /> Onboarding
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-6">
        {!canEdit && (
          <p className="text-xs text-slate-400">Only owners can change onboarding. You can view the current setup.</p>
        )}
        <div>
          <h3 className="section-label mb-2">1. Site location</h3>
          <SiteForm key={onboarding.site?.id ?? 'new'} site={onboarding.site} canEdit={canEdit} onSaved={onChanged} />
        </div>
        <div>
          <h3 className="section-label mb-2">2. Biometric policy</h3>
          <PolicyPanel onboarding={onboarding} canEdit={canEdit} onChanged={onChanged} />
        </div>
        <div>
          <h3 className="section-label mb-2">3. Cameras</h3>
          <p className="text-xs text-slate-400 mb-2">
            Turning face recognition off or narrowing a camera&apos;s audience applies immediately. Turning it on, or
            classifying a camera as employees-only or consented-only, needs a second approval.
          </p>
          {onboarding.cameras.length === 0 ? (
            <p className="text-sm text-slate-500">No cameras yet. Add cameras in Settings first.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm min-w-[760px]">
                <caption className="sr-only">Face recognition settings per camera</caption>
                <thead>
                  <tr className="text-left text-xs text-slate-500">
                    <th scope="col" className="pb-2 pr-3 font-medium">Camera</th>
                    <th scope="col" className="pb-2 pr-3 font-medium">Who it sees</th>
                    <th scope="col" className="pb-2 pr-3 font-medium">Face recognition</th>
                    <th scope="col" className="pb-2 pr-3 font-medium">Compliance gate</th>
                    <th scope="col" className="pb-2 pr-3 font-medium">Automatic enrollment</th>
                    <th scope="col" className="pb-2 font-medium">Approval</th>
                  </tr>
                </thead>
                <tbody>
                  {onboarding.cameras.map((camera) => (
                    <CameraRow
                      key={camera.id}
                      camera={camera}
                      pending={pendingFor(camera.id, pending)}
                      canEdit={canEdit}
                      ownerCount={ownerCount}
                      onUpdate={updateCamera}
                    />
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
