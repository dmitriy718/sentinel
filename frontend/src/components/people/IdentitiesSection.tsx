import { useId, useState } from 'react';
import { Combine, Link2, Loader2, Pencil, Trash2, Users } from 'lucide-react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/Card';
import { useToast } from '@/components/ToastContext';
import { faces, type FaceIdentity, type FaceRelease } from '@/lib/api';
import { AuthedImage } from './AuthedImage';
import { Dialog } from './Dialog';
import { errorMessage, expiresLabel, formatWhen, releaseActive, type PeopleViewer } from './shared';

export type IdentityFilter = 'all' | 'provisional' | 'linked';

/** Neutral styling on purpose: an automatic enrollment is not an achievement. */
const NEUTRAL_BADGE = 'badge bg-slate-500/10 text-slate-300 border border-slate-500/30';
const PROVISIONAL_LABEL = 'auto-enrolled · unverified';
const RENAME_BLOCKED = 'Link this identity to a signed release before naming it.';

type Action =
  | { kind: 'link'; identity: FaceIdentity }
  | { kind: 'rename'; identity: FaceIdentity }
  | { kind: 'merge'; identity: FaceIdentity }
  | { kind: 'erase'; identity: FaceIdentity };

function displayName(identity: FaceIdentity): string {
  return identity.name || `Identity #${identity.id}`;
}

function LinkDialog({ identity, releases, now, onClose, onDone }: {
  identity: FaceIdentity; releases: FaceRelease[]; now: number; onClose: () => void; onDone: () => void;
}) {
  const { addToast } = useToast();
  const id = useId();
  const eligible = releases.filter((r) => releaseActive(r, now) && r.covers_auto_enrollment);
  const [releaseId, setReleaseId] = useState<string>(eligible[0] ? String(eligible[0].id) : '');
  const [name, setName] = useState(eligible[0]?.signer_name ?? '');
  const [busy, setBusy] = useState(false);

  const chooseRelease = (value: string) => {
    setReleaseId(value);
    const release = eligible.find((r) => String(r.id) === value);
    setName(release?.signer_name ?? '');
  };

  const submit = async () => {
    if (!releaseId) return;
    setBusy(true);
    try {
      await faces.linkIdentity(identity.id, { release_id: Number(releaseId), name: name.trim() || undefined });
      addToast('Identity linked to the signed release', 'success');
      onDone();
    } catch (err) {
      addToast(errorMessage(err, 'Could not link the identity'), 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      title={`Link ${displayName(identity)} to a signed release`}
      onClose={onClose}
      description="Linking confirms this person signed a release on the roster. The identity then keeps the release's name and retention instead of expiring after 7 days."
      footer={(
        <>
          <button type="button" className="btn-secondary text-sm" onClick={onClose}>Cancel</button>
          <button type="button" className="btn-primary text-sm flex items-center gap-2" onClick={submit}
            disabled={busy || !releaseId}>
            {busy && <Loader2 className="w-4 h-4 motion-safe:animate-spin" aria-hidden="true" />}
            Link identity
          </button>
        </>
      )}
    >
      {eligible.length === 0 ? (
        <p className="text-sm text-amber-300">
          No current release covers enrollment. Add the person&apos;s signed release to the roster first.
        </p>
      ) : (
        <>
          <label htmlFor={`${id}-release`} className="block text-sm text-slate-300">Signed release</label>
          <select id={`${id}-release`} className="input-field" value={releaseId}
            onChange={(e) => chooseRelease(e.target.value)}>
            {eligible.map((release) => (
              <option key={release.id} value={release.id}>
                {release.signer_name} (signed {new Date(release.signed_at).toLocaleDateString()})
              </option>
            ))}
          </select>
          <label htmlFor={`${id}-name`} className="block text-sm text-slate-300">Name to show</label>
          <input id={`${id}-name`} className="input-field" value={name} maxLength={100}
            onChange={(e) => setName(e.target.value)} />
          <p className="text-xs text-slate-500">Defaults to the signer&apos;s name.</p>
        </>
      )}
    </Dialog>
  );
}

function RenameDialog({ identity, onClose, onDone }: { identity: FaceIdentity; onClose: () => void; onDone: () => void }) {
  const { addToast } = useToast();
  const id = useId();
  const [name, setName] = useState(identity.name);
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setBusy(true);
    try {
      await faces.renameIdentity(identity.id, name.trim());
      addToast('Name updated', 'success');
      onDone();
    } catch (err) {
      addToast(errorMessage(err, 'Could not rename the identity'), 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      title={`Rename ${displayName(identity)}`}
      onClose={onClose}
      footer={(
        <>
          <button type="button" className="btn-secondary text-sm" onClick={onClose}>Cancel</button>
          <button type="button" className="btn-primary text-sm flex items-center gap-2" onClick={submit}
            disabled={busy || !name.trim()}>
            {busy && <Loader2 className="w-4 h-4 motion-safe:animate-spin" aria-hidden="true" />}
            Save name
          </button>
        </>
      )}
    >
      <label htmlFor={`${id}-name`} className="block text-sm text-slate-300">Name</label>
      <input id={`${id}-name`} className="input-field" value={name} maxLength={100}
        onChange={(e) => setName(e.target.value)} />
    </Dialog>
  );
}

function MergeDialog({ identity, identities, onClose, onDone }: {
  identity: FaceIdentity; identities: FaceIdentity[]; onClose: () => void; onDone: () => void;
}) {
  const { addToast } = useToast();
  const id = useId();
  const others = identities.filter((other) => other.id !== identity.id);
  const [mergeId, setMergeId] = useState<string>(others[0] ? String(others[0].id) : '');
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    if (!mergeId) return;
    setBusy(true);
    try {
      await faces.mergeIdentities(identity.id, Number(mergeId));
      addToast('Duplicate merged', 'success');
      onDone();
    } catch (err) {
      addToast(errorMessage(err, 'Could not merge the identities'), 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      title={`Merge a duplicate into ${displayName(identity)}`}
      onClose={onClose}
      description="Use this when the same person was enrolled twice. The duplicate's face samples (up to 5 in total) and sightings move to this identity, and the duplicate is deleted."
      footer={(
        <>
          <button type="button" className="btn-secondary text-sm" onClick={onClose}>Cancel</button>
          <button type="button" className="btn-primary text-sm flex items-center gap-2" onClick={submit}
            disabled={busy || !mergeId}>
            {busy && <Loader2 className="w-4 h-4 motion-safe:animate-spin" aria-hidden="true" />}
            Merge duplicate
          </button>
        </>
      )}
    >
      {others.length === 0 ? (
        <p className="text-sm text-slate-400">There are no other identities to merge.</p>
      ) : (
        <>
          <label htmlFor={`${id}-dup`} className="block text-sm text-slate-300">Duplicate identity</label>
          <select id={`${id}-dup`} className="input-field" value={mergeId} onChange={(e) => setMergeId(e.target.value)}>
            {others.map((other) => (
              <option key={other.id} value={other.id}>
                {displayName(other)}{other.provisional ? ` (${PROVISIONAL_LABEL})` : ''}
              </option>
            ))}
          </select>
        </>
      )}
    </Dialog>
  );
}

function EraseDialog({ identity, releases, now, onClose, onDone }: {
  identity: FaceIdentity; releases: FaceRelease[]; now: number; onClose: () => void; onDone: () => void;
}) {
  const { addToast } = useToast();
  const id = useId();
  const suppressionReleases = releases.filter((r) => r.covers_suppression && releaseActive(r, now));
  const [keepTemplate, setKeepTemplate] = useState(false);
  const [releaseId, setReleaseId] = useState<string>(
    suppressionReleases[0] ? String(suppressionReleases[0].id) : '',
  );
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setBusy(true);
    try {
      await faces.eraseIdentity(identity.id, keepTemplate && releaseId ? Number(releaseId) : undefined);
      addToast(keepTemplate ? 'Identity erased; do-not-re-enroll template kept' : 'Identity erased', 'success');
      onDone();
    } catch (err) {
      addToast(errorMessage(err, 'Could not erase the identity'), 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      title={`Erase ${displayName(identity)}?`}
      onClose={onClose}
      description="Erasing deletes this identity, its face samples and its images. Sighting records lose their link to the person. This cannot be undone."
      footer={(
        <>
          <button type="button" className="btn-secondary text-sm" onClick={onClose}>Cancel</button>
          <button type="button" className="btn-primary text-sm flex items-center gap-2" onClick={submit}
            disabled={busy || (keepTemplate && !releaseId)}>
            {busy && <Loader2 className="w-4 h-4 motion-safe:animate-spin" aria-hidden="true" />}
            Erase identity
          </button>
        </>
      )}
    >
      {suppressionReleases.length === 0 ? (
        <p className="text-xs text-slate-500">
          A do-not-re-enroll template needs a current written release that covers it. None is on the roster, so
          automatic enrollment could add this person again if they are seen.
        </p>
      ) : (
        <>
          <label htmlFor={`${id}-keep`} className="flex items-start gap-2 text-sm text-slate-300">
            <input id={`${id}-keep`} type="checkbox" className="mt-1 h-4 w-4 accent-amber-500" checked={keepTemplate}
              onChange={(e) => setKeepTemplate(e.target.checked)} />
            Keep a do-not-re-enroll template
          </label>
          <p className="text-xs text-slate-500">
            Sentinel keeps one nameless, encrypted face template so automatic enrollment skips this person. It holds no
            name or image and is deleted when the release ends or is revoked.
          </p>
          {keepTemplate && (
            <>
              <label htmlFor={`${id}-release`} className="block text-sm text-slate-300">Release that covers it</label>
              <select id={`${id}-release`} className="input-field" value={releaseId}
                onChange={(e) => setReleaseId(e.target.value)}>
                {suppressionReleases.map((release) => (
                  <option key={release.id} value={release.id}>{release.signer_name}</option>
                ))}
              </select>
            </>
          )}
        </>
      )}
    </Dialog>
  );
}

export function IdentitiesSection({
  identities,
  releases,
  viewer,
  filter,
  onFilterChange,
  now,
  onChanged,
}: {
  identities: FaceIdentity[];
  releases: FaceRelease[];
  viewer: PeopleViewer;
  filter: IdentityFilter;
  onFilterChange: (filter: IdentityFilter) => void;
  now: number;
  onChanged: () => void;
}) {
  const filterId = useId();
  const [action, setAction] = useState<Action | null>(null);
  const close = () => setAction(null);
  const done = () => {
    setAction(null);
    onChanged();
  };

  return (
    <Card variant="glass">
      <CardHeader className="flex flex-wrap items-center justify-between gap-3">
        <CardTitle className="flex items-center gap-2">
          <Users className="w-4 h-4 text-horizon-500" aria-hidden="true" /> Identities
        </CardTitle>
        <div className="flex items-center gap-2">
          <label htmlFor={filterId} className="text-xs text-slate-400">Show</label>
          <select id={filterId} className="input-field py-1.5 w-auto" value={filter}
            onChange={(e) => onFilterChange(e.target.value as IdentityFilter)}>
            <option value="all">All identities</option>
            <option value="provisional">Auto-enrolled, unverified</option>
            <option value="linked">Linked to a release</option>
          </select>
        </div>
      </CardHeader>
      <CardContent>
        {identities.length === 0 ? (
          <p className="text-sm text-slate-500">No identities to show.</p>
        ) : (
          <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3" aria-label="Identities">
            {identities.map((identity) => {
              const name = displayName(identity);
              const expires = expiresLabel(identity.expires_at, now);
              const renameHelpId = `${filterId}-rename-${identity.id}`;
              return (
                <li key={identity.id} className="rounded-lg border border-slate-700 p-3 flex gap-3"
                  data-testid="identity-card">
                  <AuthedImage
                    path={identity.has_thumbnail ? faces.identityThumbnailPath(identity.id) : null}
                    alt={`Face thumbnail for ${name}`}
                    className="w-20 h-20 rounded-md flex-shrink-0"
                  />
                  <div className="min-w-0 flex-1 space-y-1">
                    <p className="font-medium text-slate-200 truncate">{name}</p>
                    {identity.provisional ? (
                      <span className={NEUTRAL_BADGE}>{PROVISIONAL_LABEL}</span>
                    ) : (
                      <span className={NEUTRAL_BADGE}>linked to a signed release</span>
                    )}
                    {expires && <p className="text-xs text-slate-400">{expires}</p>}
                    {viewer.role === 'owner' && (
                      <p className="text-xs text-slate-500">
                        Last seen {formatWhen(identity.last_seen_at)} · {identity.sighting_count ?? 0} sightings
                      </p>
                    )}
                    <div className="flex flex-wrap gap-1.5 pt-1">
                      {identity.provisional && (
                        <button type="button" className="btn-secondary text-xs py-1 px-2 flex items-center gap-1"
                          onClick={() => setAction({ kind: 'link', identity })}
                          aria-label={`Link ${name} to a release`}>
                          <Link2 className="w-3 h-3" aria-hidden="true" /> Link
                        </button>
                      )}
                      <button type="button" className="btn-secondary text-xs py-1 px-2 flex items-center gap-1 disabled:opacity-50 disabled:cursor-not-allowed"
                        disabled={identity.provisional}
                        aria-describedby={identity.provisional ? renameHelpId : undefined}
                        onClick={() => setAction({ kind: 'rename', identity })}
                        aria-label={`Rename ${name}`}>
                        <Pencil className="w-3 h-3" aria-hidden="true" /> Rename
                      </button>
                      <button type="button" className="btn-secondary text-xs py-1 px-2 flex items-center gap-1"
                        onClick={() => setAction({ kind: 'merge', identity })}
                        aria-label={`Merge a duplicate into ${name}`}>
                        <Combine className="w-3 h-3" aria-hidden="true" /> Merge
                      </button>
                      <button type="button" className="btn-secondary text-xs py-1 px-2 flex items-center gap-1"
                        onClick={() => setAction({ kind: 'erase', identity })}
                        aria-label={`Erase ${name}`}>
                        <Trash2 className="w-3 h-3" aria-hidden="true" /> Erase
                      </button>
                    </div>
                    {identity.provisional && (
                      <p id={renameHelpId} className="text-xs text-slate-500">{RENAME_BLOCKED}</p>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </CardContent>
      {action?.kind === 'link' && (
        <LinkDialog identity={action.identity} releases={releases} now={now} onClose={close} onDone={done} />
      )}
      {action?.kind === 'rename' && <RenameDialog identity={action.identity} onClose={close} onDone={done} />}
      {action?.kind === 'merge' && (
        <MergeDialog identity={action.identity} identities={identities} onClose={close} onDone={done} />
      )}
      {action?.kind === 'erase' && (
        <EraseDialog identity={action.identity} releases={releases} now={now} onClose={close} onDone={done} />
      )}
    </Card>
  );
}
