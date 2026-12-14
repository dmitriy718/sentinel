import { useId, useState, type FormEvent } from 'react';
import { FileSignature, Loader2, ShieldOff } from 'lucide-react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { useToast } from '@/components/ToastContext';
import { faces, type FaceRelease } from '@/lib/api';
import { Dialog } from './Dialog';
import { errorMessage, formatDate, releaseState, sha256Hex } from './shared';

const STATE_VARIANT = { Active: 'success', Revoked: 'low', Ended: 'low' } as const;

function toIso(date: string): string {
  return new Date(`${date}T00:00:00`).toISOString();
}

function AddReleaseForm({ onAdded }: { onAdded: () => void }) {
  const { addToast } = useToast();
  const id = useId();
  const [signer, setSigner] = useState('');
  const [signedAt, setSignedAt] = useState('');
  const [termEnd, setTermEnd] = useState('');
  const [hash, setHash] = useState<string | null>(null);
  const [fileName, setFileName] = useState<string | null>(null);
  const [hashing, setHashing] = useState(false);
  const [coversAuto, setCoversAuto] = useState(true);
  const [coversSuppression, setCoversSuppression] = useState(false);
  const [isMinor, setIsMinor] = useState(false);
  const [parental, setParental] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const onFile = async (file: File | undefined) => {
    setHash(null);
    setFileName(file?.name ?? null);
    if (!file) return;
    setHashing(true);
    try {
      setHash(await sha256Hex(file));
    } catch {
      setError('Could not read the file to compute its fingerprint.');
    } finally {
      setHashing(false);
    }
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    setError(null);
    if (!hash) {
      setError('Choose the signed release file so Sentinel can compute its fingerprint.');
      return;
    }
    if (isMinor && !parental) {
      setError('A minor needs a verified parental release.');
      return;
    }
    setSaving(true);
    try {
      await faces.addRelease({
        signer_name: signer.trim(),
        signed_at: toIso(signedAt),
        term_end: toIso(termEnd),
        release_doc_sha256: hash,
        covers_auto_enrollment: coversAuto,
        covers_suppression: coversSuppression,
        is_minor: isMinor,
        parental_release: isMinor && parental,
      });
      addToast('Release added to the roster', 'success');
      setSigner('');
      setSignedAt('');
      setTermEnd('');
      setHash(null);
      setFileName(null);
      setCoversAuto(true);
      setCoversSuppression(false);
      setIsMinor(false);
      setParental(false);
      form.reset();
      onAdded();
    } catch (err) {
      setError(errorMessage(err, 'Could not add the release'));
    } finally {
      setSaving(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-3 rounded-lg border border-slate-700 p-3" aria-label="Add a signed release">
      <h3 className="section-label">Add a signed release</h3>
      <div className="grid gap-3 sm:grid-cols-3">
        <label className="block text-sm text-slate-300">
          Signer name
          <input className="input-field mt-1" value={signer} onChange={(e) => setSigner(e.target.value)} required
            maxLength={100} />
        </label>
        <label className="block text-sm text-slate-300">
          Signed on
          <input type="date" className="input-field mt-1" value={signedAt} onChange={(e) => setSignedAt(e.target.value)}
            required />
        </label>
        <label className="block text-sm text-slate-300">
          Release ends on
          <input type="date" className="input-field mt-1" value={termEnd} onChange={(e) => setTermEnd(e.target.value)}
            required />
        </label>
      </div>
      <div>
        <label htmlFor={`${id}-file`} className="block text-sm text-slate-300">Signed release document</label>
        <input
          id={`${id}-file`}
          type="file"
          className="mt-1 block text-sm text-slate-400"
          aria-describedby={`${id}-file-help`}
          onChange={(e) => void onFile(e.target.files?.[0])}
        />
        <p id={`${id}-file-help`} className="text-xs text-slate-500 mt-1">
          The file is not uploaded. Your browser computes its SHA-256 fingerprint, and only that fingerprint is stored to
          show which document was signed. Keep the signed original in your own records.
        </p>
        {hashing && <p className="text-xs text-slate-400 mt-1">Computing fingerprint…</p>}
        {hash && (
          <p className="text-xs text-slate-400 mt-1 break-all" data-testid="release-hash">
            {fileName}: SHA-256 {hash}
          </p>
        )}
      </div>
      <fieldset className="space-y-1.5">
        <legend className="text-sm text-slate-300 mb-1">What this release covers</legend>
        <label className="flex items-center gap-2 text-sm text-slate-300">
          <input type="checkbox" className="h-4 w-4 accent-amber-500" checked={coversAuto}
            onChange={(e) => setCoversAuto(e.target.checked)} />
          Automatic enrollment and recognition
        </label>
        <label className="flex items-center gap-2 text-sm text-slate-300">
          <input type="checkbox" className="h-4 w-4 accent-amber-500" checked={coversSuppression}
            onChange={(e) => setCoversSuppression(e.target.checked)} />
          Keeping a do-not-re-enroll template after erasure
        </label>
        <label className="flex items-center gap-2 text-sm text-slate-300">
          <input type="checkbox" className="h-4 w-4 accent-amber-500" checked={isMinor}
            onChange={(e) => setIsMinor(e.target.checked)} />
          The signer is a minor
        </label>
        {isMinor && (
          <label className="flex items-center gap-2 text-sm text-slate-300 pl-6">
            <input type="checkbox" className="h-4 w-4 accent-amber-500" checked={parental}
              onChange={(e) => setParental(e.target.checked)} />
            A parent or guardian signed a verified release
          </label>
        )}
      </fieldset>
      {error && <p role="alert" className="text-sm text-red-400">{error}</p>}
      <button type="submit" className="btn-primary text-sm flex items-center gap-2" disabled={saving || hashing}>
        {saving && <Loader2 className="w-4 h-4 motion-safe:animate-spin" aria-hidden="true" />}
        Add release
      </button>
    </form>
  );
}

export function ReleaseRoster({
  releases,
  now,
  onChanged,
}: {
  releases: FaceRelease[];
  now: number;
  onChanged: () => void;
}) {
  const { addToast } = useToast();
  const [revoking, setRevoking] = useState<FaceRelease | null>(null);
  const [busy, setBusy] = useState(false);

  const confirmRevoke = async () => {
    if (!revoking) return;
    setBusy(true);
    try {
      const { data } = await faces.revokeRelease(revoking.id);
      addToast(
        data.identities_erased > 0
          ? `Release revoked; ${data.identities_erased} linked identit${data.identities_erased === 1 ? 'y' : 'ies'} erased`
          : 'Release revoked',
        'success',
      );
      setRevoking(null);
      onChanged();
    } catch (err) {
      addToast(errorMessage(err, 'Could not revoke the release'), 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card variant="glass">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <FileSignature className="w-4 h-4 text-horizon-500" aria-hidden="true" /> Release roster
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        <p className="text-xs text-slate-400">
          A person can only be named after they sign a written release. Revoking a release withdraws consent: every
          identity linked to it is erased at once.
        </p>
        <AddReleaseForm onAdded={onChanged} />
        {releases.length === 0 ? (
          <p className="text-sm text-slate-500">No releases on the roster yet.</p>
        ) : (
          <ul className="space-y-2" aria-label="Signed releases">
            {releases.map((release) => {
              const state = releaseState(release, now);
              const covers = [
                release.covers_auto_enrollment && 'enrollment',
                release.covers_suppression && 'do-not-re-enroll template',
                release.is_minor && (release.parental_release ? 'minor (parental release)' : 'minor'),
              ].filter(Boolean).join(', ');
              return (
                <li key={release.id} className="rounded-lg border border-slate-700 p-3 text-sm" data-testid="release-row">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-medium text-slate-200">{release.signer_name}</span>
                    <Badge variant={STATE_VARIANT[state]}>{state}</Badge>
                  </div>
                  <p className="text-xs text-slate-400 mt-1">
                    Signed {formatDate(release.signed_at)} · ends {formatDate(release.term_end)}
                    {covers && ` · covers ${covers}`}
                  </p>
                  <p className="text-xs text-slate-500 mt-1 font-mono break-all">
                    SHA-256 {release.release_doc_sha256.slice(0, 16)}…
                  </p>
                  {!release.revoked_at && (
                    <button
                      type="button"
                      className="btn-secondary text-xs py-1.5 mt-2 flex items-center gap-1"
                      onClick={() => setRevoking(release)}
                    >
                      <ShieldOff className="w-3 h-3" aria-hidden="true" /> Revoke
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </CardContent>
      {revoking && (
        <Dialog
          title={`Revoke ${revoking.signer_name}'s release?`}
          onClose={() => setRevoking(null)}
          description="Revoking withdraws consent immediately. Every identity linked to this release is erased, with its face images and samples, and any do-not-re-enroll template made under it is deleted. This cannot be undone."
          footer={(
            <>
              <button type="button" className="btn-secondary text-sm" onClick={() => setRevoking(null)}>Cancel</button>
              <button type="button" className="btn-primary text-sm flex items-center gap-2" onClick={confirmRevoke}
                disabled={busy}>
                {busy && <Loader2 className="w-4 h-4 motion-safe:animate-spin" aria-hidden="true" />}
                Revoke and erase
              </button>
            </>
          )}
        >
          <span className="sr-only">Confirm revocation</span>
        </Dialog>
      )}
    </Card>
  );
}
