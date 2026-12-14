import { useEffect, useId, useState } from 'react';
import { History } from 'lucide-react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/Card';
import { faces, type FaceCamera, type FaceIdentity, type FaceSighting } from '@/lib/api';
import { AuthedImage } from './AuthedImage';
import { bandLabel, formatWhen } from './shared';

/** Where and when people were seen. Owner-only, and every view is audited. */
export function SightingsTimeline({
  identities,
  cameras,
  refreshKey,
}: {
  identities: FaceIdentity[];
  cameras: FaceCamera[];
  refreshKey: number;
}) {
  const filterId = useId();
  const [identityId, setIdentityId] = useState('');
  const [result, setResult] = useState<{ key: string; sightings: FaceSighting[] | null } | null>(null);
  const requestKey = `${identityId}:${refreshKey}`;

  useEffect(() => {
    let active = true;
    faces.listSightings({ identity_id: identityId ? Number(identityId) : undefined, limit: 50 })
      .then(({ data }) => {
        if (active) setResult({ key: requestKey, sightings: data });
      })
      .catch(() => {
        if (active) setResult({ key: requestKey, sightings: null });
      });
    return () => {
      active = false;
    };
  }, [identityId, requestKey]);

  const loading = result?.key !== requestKey;
  const sightings = result?.sightings;
  const names = new Map(identities.map((identity) => [identity.id, identity.name || `Identity #${identity.id}`]));
  const cameraNames = new Map(cameras.map((camera) => [camera.id, camera.name]));

  return (
    <Card variant="glass">
      <CardHeader className="flex flex-wrap items-center justify-between gap-3">
        <CardTitle className="flex items-center gap-2">
          <History className="w-4 h-4 text-horizon-500" aria-hidden="true" /> Sightings
        </CardTitle>
        <div className="flex items-center gap-2">
          <label htmlFor={filterId} className="text-xs text-slate-400">Person</label>
          <select id={filterId} className="input-field py-1.5 w-auto" value={identityId}
            onChange={(e) => setIdentityId(e.target.value)}>
            <option value="">Everyone</option>
            {identities.map((identity) => (
              <option key={identity.id} value={identity.id}>{names.get(identity.id)}</option>
            ))}
          </select>
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        <p className="text-xs text-slate-400">
          Only owners can see where and when people were seen, and each view is recorded in the audit log. Match bands
          come from similarity, which is not a probability.
        </p>
        {loading && <p className="text-sm text-slate-500">Loading sightings…</p>}
        {!loading && sightings === null && <p className="text-sm text-red-400">Could not load sightings.</p>}
        {!loading && sightings && sightings.length === 0 && <p className="text-sm text-slate-500">No sightings yet.</p>}
        {!loading && sightings && sightings.length > 0 && (
          <ol className="space-y-2" aria-label="Sightings, newest first">
            {sightings.map((sighting) => {
              const name = sighting.identity_id !== null
                ? names.get(sighting.identity_id) ?? `Identity #${sighting.identity_id}`
                : 'Erased identity';
              return (
                <li key={sighting.id} className="flex items-center gap-3 rounded-lg border border-slate-800 p-2"
                  data-testid="sighting-row">
                  <AuthedImage
                    path={sighting.has_thumbnail ? faces.sightingThumbnailPath(sighting.id) : null}
                    alt={`Face thumbnail for ${name}`}
                    className="w-12 h-12 rounded flex-shrink-0"
                  />
                  <div className="min-w-0 text-sm">
                    <p className="text-slate-200 truncate">
                      {name}
                      {sighting.provisional && <span className="text-xs text-slate-400"> · auto-enrolled · unverified</span>}
                    </p>
                    <p className="text-xs text-slate-400">
                      {formatWhen(sighting.seen_at)} · {cameraNames.get(sighting.camera_id) ?? `Camera #${sighting.camera_id}`}
                      {' · '}{bandLabel(sighting.band)}
                    </p>
                  </div>
                </li>
              );
            })}
          </ol>
        )}
      </CardContent>
    </Card>
  );
}
