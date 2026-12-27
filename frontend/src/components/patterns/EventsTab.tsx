import { useCallback, useEffect, useState } from 'react';
import { Activity, EyeOff, Film, Loader2 } from 'lucide-react';
import { cn, formatTimeAgo } from '@/lib/utils';
import {
  patterns as patternsApi,
  type PatternEventDetail,
  type PatternEventSummary,
  type PatternStatusCamera,
} from '@/lib/api';
import {
  PATTERN_CATALOG,
  PATTERN_KEYS,
  PATTERN_STAGES,
  STAGE_PRESENTATION,
  feedbackLabelText,
  patternDisplayLabel,
} from '@/lib/patterns';
import StageBadge from './StageBadge';
import EventDetailPanel from './EventDetailPanel';

export default function EventsTab({
  cameras,
  role,
}: {
  cameras: PatternStatusCamera[];
  role: string;
}) {
  const isPrivileged = role === 'owner' || role === 'admin';
  const [cameraFilter, setCameraFilter] = useState<string>('');
  const [patternFilter, setPatternFilter] = useState<string>('');
  const [stageFilter, setStageFilter] = useState<string>('');
  const [shadowFilter, setShadowFilter] = useState<'all' | 'live' | 'shadow'>('all');

  const [events, setEvents] = useState<PatternEventSummary[]>([]);
  const [nextBeforeId, setNextBeforeId] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [detail, setDetail] = useState<PatternEventDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  const buildParams = useCallback(
    (beforeId?: number) => ({
      ...(cameraFilter ? { camera_id: Number(cameraFilter) } : {}),
      ...(patternFilter ? { pattern: patternFilter } : {}),
      ...(stageFilter ? { stage: stageFilter } : {}),
      ...(isPrivileged && shadowFilter !== 'all' ? { shadow: shadowFilter === 'shadow' } : {}),
      ...(beforeId ? { before_id: beforeId } : {}),
      limit: 50,
    }),
    [cameraFilter, patternFilter, stageFilter, isPrivileged, shadowFilter],
  );

  useEffect(() => {
    let active = true;
    patternsApi
      .listEvents(buildParams())
      .then(({ data }) => {
        if (!active) return;
        setEvents(data.events);
        setNextBeforeId(data.next_before_id);
        setError(null);
        setSelectedId((prev) => {
          if (data.events.length === 0) return null;
          return prev !== null && data.events.some((e) => e.id === prev) ? prev : data.events[0].id;
        });
        if (data.events.length === 0) setDetail(null);
      })
      .catch(() => {
        if (active) setError('Could not load Early Warning events.');
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [buildParams, refreshKey]);

  useEffect(() => {
    if (selectedId === null) return;
    let active = true;
    patternsApi
      .getEvent(selectedId)
      .then(({ data }) => {
        if (active) setDetail(data);
      })
      .catch(() => {
        if (active) setDetail(null);
      })
      .finally(() => {
        if (active) setDetailLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selectedId, refreshKey]);

  const handleLoadMore = async () => {
    if (!nextBeforeId) return;
    setLoadingMore(true);
    try {
      const { data } = await patternsApi.listEvents(buildParams(nextBeforeId));
      setEvents((prev) => [...prev, ...data.events]);
      setNextBeforeId(data.next_before_id);
      setError(null);
    } catch {
      setError('Could not load older Early Warning events.');
    } finally {
      setLoadingMore(false);
    }
  };

  const handleFeedbackSaved = () => {
    setRefreshKey((k) => k + 1);
  };

  return (
    <div className="space-y-4">
      {/* Filters */}
      <div className="glass-card flex flex-wrap items-center gap-3 p-3.5">
        <div className="flex items-center gap-2">
          <label htmlFor="ew-filter-camera" className="text-xs font-medium text-slate-300">
            Camera
          </label>
          <select
            id="ew-filter-camera"
            value={cameraFilter}
            onChange={(e) => setCameraFilter(e.target.value)}
            className="input-field w-auto py-1.5 text-xs"
          >
            <option value="">All cameras</option>
            {cameras.map((cam) => (
              <option key={cam.camera_id} value={cam.camera_id}>
                {cam.name ?? `Camera ${cam.camera_id}`}
              </option>
            ))}
          </select>
        </div>

        <div className="flex items-center gap-2">
          <label htmlFor="ew-filter-pattern" className="text-xs font-medium text-slate-300">
            Pattern
          </label>
          <select
            id="ew-filter-pattern"
            value={patternFilter}
            onChange={(e) => setPatternFilter(e.target.value)}
            className="input-field w-auto py-1.5 text-xs"
          >
            <option value="">All patterns</option>
            {PATTERN_KEYS.map((key) => (
              <option key={key} value={key}>
                {PATTERN_CATALOG[key].label}
              </option>
            ))}
          </select>
        </div>

        <div className="flex items-center gap-2">
          <label htmlFor="ew-filter-stage" className="text-xs font-medium text-slate-300">
            Stage
          </label>
          <select
            id="ew-filter-stage"
            value={stageFilter}
            onChange={(e) => setStageFilter(e.target.value)}
            className="input-field w-auto py-1.5 text-xs"
          >
            <option value="">All stages</option>
            {PATTERN_STAGES.map((stage) => (
              <option key={stage} value={stage}>
                {STAGE_PRESENTATION[stage].label}
              </option>
            ))}
          </select>
        </div>

        {isPrivileged && (
          <div className="flex items-center gap-2">
            <label htmlFor="ew-filter-shadow" className="text-xs font-medium text-slate-300">
              Mode
            </label>
            <select
              id="ew-filter-shadow"
              value={shadowFilter}
              onChange={(e) => setShadowFilter(e.target.value as 'all' | 'live' | 'shadow')}
              className="input-field w-auto py-1.5 text-xs"
            >
              <option value="all">All events</option>
              <option value="live">Live alerts only</option>
              <option value="shadow">Shadow pilot only</option>
            </select>
          </div>
        )}
      </div>

      {error && (
        <p role="alert" className="text-sm text-red-400">
          {error}
        </p>
      )}

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-12">
        {/* Events Queue */}
        <div className="space-y-2.5 xl:col-span-6">
          {loading ? (
            <div className="glass-card flex items-center justify-center gap-2 p-10 text-sm text-slate-400">
              <Loader2 className="h-5 w-5 animate-spin" aria-hidden="true" />
              <span>Loading Early Warning events…</span>
            </div>
          ) : events.length === 0 ? (
            <div className="glass-card p-10 text-center">
              <Activity className="mx-auto mb-2 h-9 w-9 text-slate-600" aria-hidden="true" />
              <p className="font-medium text-slate-300">No physical-pattern events found</p>
              <p className="mt-1 text-xs text-slate-400">
                Adjust the filters or wait for new activity on enabled cameras.
              </p>
            </div>
          ) : (
            <>
              {events.map((ev) => {
                const selected = ev.id === selectedId;
                return (
                  <button
                    key={ev.id}
                    type="button"
                    onClick={() => {
                      if (ev.id !== selectedId) {
                        setDetailLoading(true);
                        setSelectedId(ev.id);
                      }
                    }}
                    aria-current={selected ? 'true' : undefined}
                    className={cn(
                      'glass-card-hover w-full p-3.5 text-left transition-all focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-horizon-400',
                      selected && 'ring-1 ring-horizon-500 bg-horizon-500/5',
                    )}
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0 space-y-1.5">
                        <div className="flex flex-wrap items-center gap-2">
                          <StageBadge stage={ev.stage} size="xs" />
                          {ev.shadow && (
                            <span className="inline-flex items-center gap-1 rounded-full border border-indigo-400/35 bg-indigo-500/15 px-2 py-0.5 text-[10px] font-semibold text-indigo-200">
                              <EyeOff className="h-2.5 w-2.5" aria-hidden="true" />
                              Shadow
                            </span>
                          )}
                          {ev.has_clip && (
                            <span className="inline-flex items-center gap-1 rounded-full border border-slate-600 bg-slate-800 px-2 py-0.5 text-[10px] text-slate-300">
                              <Film className="h-2.5 w-2.5" aria-hidden="true" />
                              Clip
                            </span>
                          )}
                        </div>
                        <p className="text-sm font-semibold text-slate-100">
                          {ev.label || patternDisplayLabel(ev.pattern)}
                        </p>
                        <p className="text-xs text-slate-400">
                          <span className="font-medium text-slate-300">
                            {ev.camera_name ?? `Camera ${ev.camera_id}`}
                          </span>
                          {' · '}
                          <span>
                            Event score: <strong className="font-mono text-slate-200">{ev.score.toFixed(2)}</strong>
                            {ev.calibrated ? ' (calibrated)' : ' (uncalibrated)'}
                          </span>
                        </p>
                        {ev.signals.length > 0 && (
                          <div className="flex flex-wrap gap-1 pt-0.5">
                            {ev.signals.map((sig) => (
                              <span
                                key={sig.name}
                                className="rounded bg-slate-800/90 px-2 py-0.5 text-[11px] text-slate-300"
                              >
                                {sig.label} ({sig.level})
                              </span>
                            ))}
                          </div>
                        )}
                      </div>

                      <div className="flex shrink-0 flex-col items-end gap-1 text-xs text-slate-400">
                        {ev.created_at && <span>{formatTimeAgo(ev.created_at)}</span>}
                        {ev.feedback.mine && (
                          <span className="rounded-full border border-emerald-400/30 bg-emerald-500/10 px-2 py-0.5 text-[10px] text-emerald-200">
                            {feedbackLabelText(ev.feedback.mine)}
                          </span>
                        )}
                      </div>
                    </div>
                  </button>
                );
              })}

              {nextBeforeId !== null && (
                <button
                  type="button"
                  disabled={loadingMore}
                  onClick={() => void handleLoadMore()}
                  className="btn-secondary w-full py-2 text-xs"
                >
                  {loadingMore ? 'Loading older events…' : 'Load older events'}
                </button>
              )}
            </>
          )}
        </div>

        {/* Event Detail Drawer / Panel */}
        <div className="xl:col-span-6">
          {detailLoading && !detail ? (
            <div className="glass-card flex items-center justify-center gap-2 p-10 text-sm text-slate-400">
              <Loader2 className="h-5 w-5 animate-spin" aria-hidden="true" />
              <span>Loading event details…</span>
            </div>
          ) : detail ? (
            <EventDetailPanel
              key={`${detail.id}-${detail.feedback.mine ?? ''}-${detail.feedback.count}`}
              detail={detail}
              role={role}
              onFeedbackSaved={handleFeedbackSaved}
            />
          ) : (
            <div className="glass-card p-10 text-center text-sm text-slate-400">
              Select an event to inspect its video clip, physical signals, stage playbook, and review controls.
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
