import { useId, useState, type FormEvent } from 'react';
import { Check, Loader2, PauseCircle, Power, UserPlus, X } from 'lucide-react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { useToast } from '@/components/ToastContext';
import { faces, footage, type FaceCamera, type FaceOnboarding, type FootageChangeRequest } from '@/lib/api';
import { approvalOption, audienceLabel, errorMessage, formatWhen, type PeopleViewer } from './shared';

function describeRequest(request: FootageChangeRequest, cameras: FaceCamera[]): string {
  const params = request.params;
  const parts: string[] = [];
  if (typeof params.camera_id === 'number') {
    const camera = cameras.find((c) => c.id === params.camera_id);
    parts.push(camera ? `Camera: ${camera.name}` : `Camera #${params.camera_id}`);
  }
  if (typeof params.audience === 'string') parts.push(`New audience: ${audienceLabel(params.audience)}`);
  if (typeof params.daily_cap === 'number') parts.push(`Daily cap: ${params.daily_cap} new people`);
  return parts.join(' · ');
}

export function PendingFaceRequests({
  requests,
  cameras,
  viewer,
  ownerCount,
  now,
  onChanged,
}: {
  requests: FootageChangeRequest[];
  cameras: FaceCamera[];
  viewer: PeopleViewer;
  ownerCount: number;
  now: number;
  onChanged: () => void;
}) {
  const { addToast } = useToast();
  const [busyId, setBusyId] = useState<number | null>(null);
  const open = requests.filter((r) => r.status === 'pending' || r.status === 'approved');

  const act = async (request: FootageChangeRequest, decision: 'approve' | 'reject') => {
    setBusyId(request.id);
    try {
      const { data } = decision === 'approve' ? await footage.approve(request.id) : await footage.reject(request.id);
      if (decision === 'reject') addToast('Request rejected', 'success');
      else if (data.status === 'executed') addToast('Approved and applied', 'success');
      else if (data.status === 'failed') addToast(data.failure_reason || 'The change could not be applied', 'error');
      else addToast('Approval recorded', 'success');
      onChanged();
    } catch (err) {
      addToast(errorMessage(err, 'Could not update the request'), 'error');
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="space-y-2">
      <h3 className="section-label">Changes awaiting approval</h3>
      {open.length === 0 && <p className="text-sm text-slate-500">Nothing is waiting for approval.</p>}
      {open.map((request) => {
        const option = approvalOption(request, viewer, ownerCount, now);
        const details = describeRequest(request, cameras);
        return (
          <div key={request.id} className="rounded-lg border border-slate-700 p-3 text-sm" data-testid="face-change-request">
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium text-slate-200">{request.description}</span>
              <Badge variant={request.status === 'pending' ? 'medium' : 'info'}>
                {request.status === 'pending' ? 'Awaiting approval' : 'Approved'}
              </Badge>
            </div>
            {details && <p className="text-xs text-slate-400 mt-1">{details}</p>}
            <p className="text-xs text-slate-500 mt-1">
              Requested {formatWhen(request.created_at)} · approvals {request.approved_by.length}/{request.required_approvals}
              {request.expires_at && ` · expires ${formatWhen(request.expires_at)}`}
            </p>
            {option.note && <p className="text-xs text-slate-400 mt-1">{option.note}</p>}
            {request.status === 'pending' && (option.show || viewer.role === 'owner') && (
              <div className="flex gap-2 mt-2">
                {option.show && (
                  <button
                    type="button"
                    className="btn-primary text-xs py-1.5 flex items-center gap-1"
                    disabled={busyId === request.id}
                    onClick={() => act(request, 'approve')}
                  >
                    {busyId === request.id
                      ? <Loader2 className="w-3 h-3 motion-safe:animate-spin" aria-hidden="true" />
                      : <Check className="w-3 h-3" aria-hidden="true" />}
                    {option.label}
                  </button>
                )}
                {viewer.role === 'owner' && (
                  <button
                    type="button"
                    className="btn-secondary text-xs py-1.5 flex items-center gap-1"
                    disabled={busyId === request.id}
                    onClick={() => act(request, 'reject')}
                  >
                    <X className="w-3 h-3" aria-hidden="true" /> Reject
                  </button>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

export function AutoEnrollSection({
  onboarding,
  viewer,
  ownerCount,
  now,
  onChanged,
}: {
  onboarding: FaceOnboarding;
  viewer: PeopleViewer;
  ownerCount: number;
  now: number;
  onChanged: () => void;
}) {
  const { addToast } = useToast();
  const attestId = useId();
  const settings = onboarding.auto_enroll;
  const [attested, setAttested] = useState(false);
  const [dailyCap, setDailyCap] = useState(String(settings.daily_cap));
  const [busy, setBusy] = useState<'request' | 'off' | null>(null);
  const isOwner = viewer.role === 'owner';
  const usSite = onboarding.site?.country === 'US';
  const paused = settings.paused_until && new Date(settings.paused_until).getTime() > now;
  const pendingEnable = onboarding.pending_requests.some(
    (r) => r.action === 'faces.auto_enroll.enable' && r.status === 'pending',
  );
  const capNumber = Number(dailyCap);
  const capValid = Number.isInteger(capNumber) && capNumber >= 1 && capNumber <= 500;

  const request = async (event: FormEvent) => {
    event.preventDefault();
    if (!attested || !capValid) return;
    setBusy('request');
    try {
      const { data } = await faces.requestAutoEnroll({
        attested: true,
        attestation_version: settings.attestation_version,
        daily_cap: capNumber,
      });
      addToast(data.detail || 'Request recorded', data.status === 'pending_approval' ? 'info' : 'success');
      setAttested(false);
      onChanged();
    } catch (err) {
      addToast(errorMessage(err, 'Could not request automatic enrollment'), 'error');
    } finally {
      setBusy(null);
    }
  };

  const turnOff = async () => {
    setBusy('off');
    try {
      await faces.disableAutoEnroll();
      addToast('Automatic enrollment turned off', 'success');
      onChanged();
    } catch (err) {
      addToast(errorMessage(err, 'Could not turn off automatic enrollment'), 'error');
    } finally {
      setBusy(null);
    }
  };

  return (
    <Card variant="glass">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <UserPlus className="w-4 h-4 text-horizon-500" aria-hidden="true" /> Automatic enrollment
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap items-center gap-2 text-sm" data-testid="auto-enroll-state">
          <span className="text-slate-300">Status:</span>
          <Badge variant={settings.enabled ? 'success' : 'low'}>{settings.enabled ? 'On' : 'Off'}</Badge>
          {settings.enabled && paused && (
            <span className="flex items-center gap-1 text-amber-300 text-xs">
              <PauseCircle className="w-3.5 h-3.5" aria-hidden="true" />
              Paused until {formatWhen(settings.paused_until)}: the daily cap was reached.
            </span>
          )}
        </div>
        <p className="text-xs text-slate-400">
          When on, people seen at consented cameras are enrolled as provisional identities. They stay unnamed and are
          erased after 7 days unless linked to a signed release on the roster.
        </p>
        {settings.enabled && (
          <button
            type="button"
            className="btn-secondary text-sm flex items-center gap-2"
            onClick={turnOff}
            disabled={busy !== null}
          >
            {busy === 'off'
              ? <Loader2 className="w-4 h-4 motion-safe:animate-spin" aria-hidden="true" />
              : <Power className="w-4 h-4" aria-hidden="true" />}
            Turn off
          </button>
        )}
        {settings.enabled && <p className="text-xs text-slate-500">Turning it off applies immediately.</p>}

        {!settings.enabled && isOwner && (
          <form onSubmit={request} className="space-y-3" aria-label="Request automatic enrollment">
            <blockquote
              className="rounded-lg border border-slate-700 bg-slate-900/50 p-3 text-sm text-slate-300 whitespace-pre-wrap"
              data-testid="attestation-text"
            >
              {settings.attestation_text}
            </blockquote>
            <label htmlFor={attestId} className="flex items-start gap-2 text-sm text-slate-300">
              <input
                id={attestId}
                type="checkbox"
                className="mt-1 h-4 w-4 accent-amber-500"
                checked={attested}
                onChange={(e) => setAttested(e.target.checked)}
              />
              I attest that the statement above is true for this site.
            </label>
            <label className="block text-sm text-slate-300 max-w-xs">
              Daily cap (new people per day)
              <input
                type="number"
                className="input-field mt-1"
                min={1}
                max={500}
                value={dailyCap}
                onChange={(e) => setDailyCap(e.target.value)}
                aria-describedby={`${attestId}-cap-help`}
              />
            </label>
            <p id={`${attestId}-cap-help`} className="text-xs text-slate-500">
              Enrollment pauses for the rest of the day once this many people were added (1 to 500).
            </p>
            {!usSite && (
              <p className="text-xs text-amber-300">Automatic enrollment is only available at US sites.</p>
            )}
            {pendingEnable && <p className="text-xs text-slate-400">A request is already awaiting approval.</p>}
            <button
              type="submit"
              className="btn-primary text-sm flex items-center gap-2"
              disabled={!attested || !capValid || !usSite || busy !== null}
            >
              {busy === 'request' && <Loader2 className="w-4 h-4 motion-safe:animate-spin" aria-hidden="true" />}
              Request automatic enrollment
            </button>
            <p className="text-xs text-slate-500">
              Turning this on needs a second approval: another owner, or for a single owner an admin or your own
              re-confirmation after 24 hours.
            </p>
          </form>
        )}
        {!settings.enabled && !isOwner && (
          <p className="text-sm text-slate-400">Only an owner can request automatic enrollment.</p>
        )}

        <PendingFaceRequests
          requests={onboarding.pending_requests}
          cameras={onboarding.cameras}
          viewer={viewer}
          ownerCount={ownerCount}
          now={now}
          onChanged={onChanged}
        />
      </CardContent>
    </Card>
  );
}
