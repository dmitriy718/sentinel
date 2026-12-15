import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Activity, FileText, Info, Sliders } from 'lucide-react';
import { cn } from '@/lib/utils';
import { auth, faces, patterns as patternsApi, type PatternStatusResponse } from '@/lib/api';
import StatusHeader from '@/components/patterns/StatusHeader';
import EventsTab from '@/components/patterns/EventsTab';
import CameraSettingsTab from '@/components/patterns/CameraSettingsTab';
import SiteGovernanceTab, { type SiteOption } from '@/components/patterns/SiteGovernanceTab';

type TabKey = 'events' | 'cameras' | 'governance';

interface TabSpec {
  key: TabKey;
  label: string;
  icon: typeof Activity;
}

const ALL_TABS: readonly TabSpec[] = [
  { key: 'events', label: 'Events Queue', icon: Activity },
  { key: 'cameras', label: 'Camera Settings', icon: Sliders },
  { key: 'governance', label: 'Site SOPs, Calibration & DPIA', icon: FileText },
] as const;

export default function EarlyWarning() {
  const [role, setRole] = useState<string>('viewer');
  const [status, setStatus] = useState<PatternStatusResponse | null>(null);
  const [siteNameMap, setSiteNameMap] = useState<Record<number, string>>({});
  const [loadError, setLoadError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<TabKey>('events');
  const [refreshKey, setRefreshKey] = useState(0);
  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({});

  useEffect(() => {
    let active = true;
    Promise.all([auth.me(), patternsApi.status()])
      .then(([meRes, statusRes]) => {
        if (!active) return;
        const nextRole = meRes.data.role || 'viewer';
        setRole(nextRole);
        setStatus(statusRes.data);
        setLoadError(null);
        if (nextRole === 'owner' || nextRole === 'admin') {
          faces
            .onboarding()
            .then(({ data }) => {
              if (active && data.site) {
                setSiteNameMap({ [data.site.id]: `${data.site.name} (${data.site.country})` });
              }
            })
            .catch(() => undefined);
        }
      })
      .catch(() => {
        if (active) setLoadError('Could not load Early Warning status. Refresh to try again.');
      });
    return () => {
      active = false;
    };
  }, [refreshKey]);

  const refreshStatus = useCallback(() => {
    setRefreshKey((k) => k + 1);
  }, []);

  const visibleTabs = useMemo<readonly TabSpec[]>(() => {
    if (role === 'owner' || role === 'admin') return ALL_TABS;
    return ALL_TABS.filter((t) => t.key !== 'cameras');
  }, [role]);

  const sites = useMemo<SiteOption[]>(() => {
    const ids = new Set<number>();
    for (const cam of status?.cameras ?? []) {
      if (typeof cam.site_id === 'number') ids.add(cam.site_id);
    }
    for (const cal of status?.calibrations ?? []) {
      if (typeof cal.site_id === 'number') ids.add(cal.site_id);
    }
    for (const idStr of Object.keys(siteNameMap)) {
      ids.add(Number(idStr));
    }
    return Array.from(ids)
      .sort((a, b) => a - b)
      .map((id) => ({ id, label: siteNameMap[id] ?? `Site #${id}` }));
  }, [status, siteNameMap]);

  const handleTabKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const idx = visibleTabs.findIndex((t) => t.key === activeTab);
    if (idx < 0) return;
    let nextIdx = idx;
    if (event.key === 'ArrowRight') nextIdx = (idx + 1) % visibleTabs.length;
    else if (event.key === 'ArrowLeft') nextIdx = (idx - 1 + visibleTabs.length) % visibleTabs.length;
    else if (event.key === 'Home') nextIdx = 0;
    else if (event.key === 'End') nextIdx = visibleTabs.length - 1;
    else return;
    event.preventDefault();
    const nextTab = visibleTabs[nextIdx];
    setActiveTab(nextTab.key);
    tabRefs.current[nextTab.key]?.focus();
  };

  return (
    <div className="space-y-6 animate-fade-in">
      {/* Page Title */}
      <div>
        <h1 className="flex items-center gap-2.5 text-2xl font-display font-bold text-slate-100">
          <Activity className="h-6 w-6 text-horizon-500" aria-hidden="true" />
          Early Warning
        </h1>
        <p className="mt-1 text-sm text-slate-400">
          Observable physical-event alerts, welfare checks, site playbooks, and threshold calibration.
        </p>
      </div>

      {/* Framing & Non-Linkage Note */}
      <div
        role="note"
        className="flex items-start gap-3 rounded-xl border border-sky-500/20 bg-sky-500/[0.06] p-4"
      >
        <Info className="mt-0.5 h-5 w-5 shrink-0 text-sky-300" aria-hidden="true" />
        <p className="text-sm text-slate-200">
          Early Warning flags observable body and group motion for a person to review on the live feed. It never identifies people, never infers emotions, and never scores work performance.
        </p>
      </div>

      {loadError && (
        <p role="alert" className="text-sm text-red-400">
          {loadError}
        </p>
      )}
      {!status && !loadError && (
        <p className="text-sm text-slate-400">Loading Early Warning status…</p>
      )}

      {status && (
        <>
          <StatusHeader status={status} />

          {/* Accessible Tabs (Modern Web Guidance: underline border on aria-selected, arrow-key focus) */}
          <div>
            <div
              role="tablist"
              aria-label="Early Warning sections"
              onKeyDown={handleTabKeyDown}
              className="flex gap-1 overflow-x-auto border-b border-slate-800"
            >
              {visibleTabs.map((tab) => {
                const selected = activeTab === tab.key;
                const Icon = tab.icon;
                return (
                  <button
                    key={tab.key}
                    ref={(el) => {
                      tabRefs.current[tab.key] = el;
                    }}
                    id={`ew-tab-${tab.key}`}
                    type="button"
                    role="tab"
                    aria-selected={selected}
                    aria-controls={`ew-panel-${tab.key}`}
                    tabIndex={selected ? 0 : -1}
                    onClick={() => setActiveTab(tab.key)}
                    className={cn(
                      'relative flex flex-none items-center gap-2 px-4 py-2.5 text-sm font-medium transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-horizon-400',
                      selected
                        ? 'border-b-2 border-horizon-400 text-horizon-400'
                        : 'border-b-2 border-transparent text-slate-400 hover:text-slate-200',
                    )}
                  >
                    <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                    <span>{tab.label}</span>
                  </button>
                );
              })}
            </div>

            <div
              id="ew-panel-events"
              role="tabpanel"
              aria-labelledby="ew-tab-events"
              hidden={activeTab !== 'events'}
            >
              {activeTab === 'events' && (
                <div className="pt-5">
                  <EventsTab cameras={status.cameras} role={role} />
                </div>
              )}
            </div>

            {(role === 'owner' || role === 'admin') && (
              <div
                id="ew-panel-cameras"
                role="tabpanel"
                aria-labelledby="ew-tab-cameras"
                hidden={activeTab !== 'cameras'}
              >
                {activeTab === 'cameras' && (
                  <div className="pt-5">
                    <CameraSettingsTab
                      cameras={status.cameras}
                      role={role}
                      onChanged={refreshStatus}
                    />
                  </div>
                )}
              </div>
            )}

            <div
              id="ew-panel-governance"
              role="tabpanel"
              aria-labelledby="ew-tab-governance"
              hidden={activeTab !== 'governance'}
            >
              {activeTab === 'governance' && (
                <div className="pt-5">
                  <SiteGovernanceTab
                    sites={sites}
                    role={role}
                    onChanged={refreshStatus}
                  />
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
