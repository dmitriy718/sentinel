import { useCallback, useEffect, useState } from 'react';
import { Info, ShieldAlert, UserCheck } from 'lucide-react';
import { auth, faces, footage, type FaceIdentity, type FaceOnboarding, type FaceRelease, type FaceStatus } from '@/lib/api';
import { StatusBanner } from '@/components/people/StatusBanner';
import { OnboardingSection } from '@/components/people/OnboardingSection';
import { AutoEnrollSection } from '@/components/people/AutoEnrollSection';
import { ReleaseRoster } from '@/components/people/ReleaseRoster';
import { IdentitiesSection, type IdentityFilter } from '@/components/people/IdentitiesSection';
import { SightingsTimeline } from '@/components/people/SightingsTimeline';
import { RECENT_ERASURE_MS, normalizeRole, type PeopleViewer } from '@/components/people/shared';

interface ManagerData {
  onboarding: FaceOnboarding | null;
  releases: FaceRelease[];
  ownerCount: number;
}

/**
 * People: face recognition onboarding, consent roster and identities.
 * Owners and admins manage it; sightings are owner-only; viewers see status.
 */
export default function People() {
  const [viewer, setViewer] = useState<PeopleViewer | null>(null);
  const [status, setStatus] = useState<FaceStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [manager, setManager] = useState<ManagerData | null>(null);
  const [identities, setIdentities] = useState<FaceIdentity[]>([]);
  const [filter, setFilter] = useState<IdentityFilter>('all');
  const [refreshKey, setRefreshKey] = useState(0);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    let active = true;
    Promise.all([auth.me(), faces.status()])
      .then(([me, faceStatus]) => {
        if (!active) return;
        setViewer({ id: me.data.id, role: normalizeRole(me.data.role) });
        setStatus(faceStatus.data);
        setLoadError(null);
      })
      .catch(() => {
        if (active) setLoadError('Sentinel could not load face recognition status. Refresh to try again.');
      });
    return () => {
      active = false;
    };
  }, [refreshKey]);

  const isManager = viewer?.role === 'owner' || viewer?.role === 'admin';

  useEffect(() => {
    if (!isManager) return;
    let active = true;
    Promise.all([
      faces.onboarding().then(({ data }) => data).catch(() => null),
      faces.listReleases().then(({ data }) => data).catch(() => [] as FaceRelease[]),
      footage.listChanges('pending').then(({ data }) => data.owner_count).catch(() => 1),
    ]).then(([onboarding, releases, ownerCount]) => {
      if (active) setManager({ onboarding, releases, ownerCount });
    });
    return () => {
      active = false;
    };
  }, [isManager, refreshKey]);

  useEffect(() => {
    if (!isManager) return;
    let active = true;
    faces.listIdentities(filter === 'all' ? undefined : filter)
      .then(({ data }) => {
        if (active) setIdentities(data);
      })
      .catch(() => {
        if (active) setIdentities([]);
      });
    return () => {
      active = false;
    };
  }, [isManager, filter, refreshKey]);

  const refresh = useCallback(() => {
    setNow(Date.now());
    setRefreshKey((key) => key + 1);
  }, []);

  const lastErasure = manager?.onboarding?.last_erasure_at;
  const recentErasure = lastErasure ? now - new Date(lastErasure).getTime() < RECENT_ERASURE_MS : false;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-display font-bold text-slate-100 flex items-center gap-2">
          <UserCheck className="w-6 h-6 text-horizon-500" aria-hidden="true" /> People
        </h1>
        <p className="text-sm text-slate-400 mt-1">Face recognition onboarding, signed releases and identities.</p>
      </div>

      <div role="note" className="rounded-xl border border-blue-500/20 bg-blue-500/[0.06] p-4 flex items-start gap-3">
        <Info className="w-5 h-5 text-blue-300 flex-shrink-0" aria-hidden="true" />
        <p className="text-sm text-slate-200">
          Face recognition is for site security only — never for productivity, attendance or behavior scoring.
        </p>
      </div>

      {recentErasure && (
        <div role="note" className="rounded-xl border border-amber-500/20 bg-amber-500/[0.06] p-4 flex items-start gap-3"
          data-testid="recent-erasure">
          <ShieldAlert className="w-5 h-5 text-amber-300 flex-shrink-0" aria-hidden="true" />
          <p className="text-sm text-slate-200">
            A recently erased person may reappear as a new provisional identity if seen again. Revoke their roster entry
            and site access.
          </p>
        </div>
      )}

      {loadError && <p role="alert" className="text-sm text-red-400">{loadError}</p>}
      {!status && !loadError && <p className="text-sm text-slate-500">Loading face recognition status…</p>}
      {status && <StatusBanner status={status} />}

      {viewer && !isManager && status && (
        <p className="text-sm text-slate-300 rounded-xl border border-slate-700 p-4" data-testid="viewer-note">
          Identities, releases and sightings are limited to owners and admins. Ask an owner or admin if you need
          something changed.
        </p>
      )}

      {viewer && isManager && manager && (
        <>
          {manager.onboarding ? (
            <>
              <OnboardingSection
                onboarding={manager.onboarding}
                viewer={viewer}
                ownerCount={manager.ownerCount}
                onChanged={refresh}
              />
              <AutoEnrollSection
                key={`${manager.onboarding.auto_enroll.daily_cap}-${manager.onboarding.auto_enroll.enabled}`}
                onboarding={manager.onboarding}
                viewer={viewer}
                ownerCount={manager.ownerCount}
                now={now}
                onChanged={refresh}
              />
            </>
          ) : (
            <p role="alert" className="text-sm text-red-400">Could not load onboarding. Refresh to try again.</p>
          )}
          <ReleaseRoster releases={manager.releases} now={now} onChanged={refresh} />
          <IdentitiesSection
            identities={identities}
            releases={manager.releases}
            viewer={viewer}
            filter={filter}
            onFilterChange={setFilter}
            now={now}
            onChanged={refresh}
          />
          {viewer.role === 'owner' ? (
            <SightingsTimeline
              identities={identities}
              cameras={manager.onboarding?.cameras ?? []}
              refreshKey={refreshKey}
            />
          ) : (
            <p className="text-sm text-slate-400 rounded-xl border border-slate-700 p-4" data-testid="sightings-owner-only">
              Sightings (where and when someone was seen) are visible to owners only.
            </p>
          )}
        </>
      )}
    </div>
  );
}
