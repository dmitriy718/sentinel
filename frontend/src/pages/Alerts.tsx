import { useCallback, useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { Activity, Bell, AlertTriangle, Eye, X, ShieldCheck, Loader2, FileStack } from 'lucide-react';
import { cn, formatTimeAgo } from '@/lib/utils';
import { Badge } from '@/components/ui/Badge';
import { Card } from '@/components/ui/Card';
import { AlertItemSkeleton } from '@/components/ui/Skeleton';
import { AlertThumbnailPreview } from '@/components/AlertThumbnailPreview';
import StageBadge from '@/components/patterns/StageBadge';
import {
  DEFAULT_SOPS,
  SOP_FOOTER,
  formatAlertScore,
  formatAlertTypeLabel,
  isPatternAlertType,
  patternStageForAlert,
} from '@/lib/patterns';
import {
  alerts as alertsApi,
  cameras as camerasApi,
  incidents as incidentsApi,
  patterns as patternsApi,
  type Alert,
  type Camera,
  type EvidenceReceipt,
  type Incident,
} from '@/lib/api';

const severityVariants: Record<string, 'critical' | 'high' | 'medium' | 'low' | 'info'> = {
  critical: 'critical',
  high: 'high',
  medium: 'medium',
  low: 'low',
  info: 'info',
};

const statusConfig: Record<string, { color: string; label: string }> = {
  new: { color: 'bg-horizon-500', label: 'New' },
  reviewed: { color: 'bg-slate-500', label: 'Reviewed' },
  false_positive: { color: 'bg-amber-500', label: 'False Positive' },
  escalated: { color: 'bg-red-500', label: 'Escalated' },
};

function AlertRowItem({
  alert,
  isSelected,
  onSelect,
  getCameraName,
  index,
}: {
  alert: Alert;
  isSelected: boolean;
  onSelect: () => void;
  getCameraName: (id: number | null) => string;
  index: number;
}) {
  const [isHovered, setIsHovered] = useState(false);
  const isPattern = isPatternAlertType(alert.alert_type);
  const patStage = patternStageForAlert(alert);
  const isWelfare = patStage === 'welfare';

  return (
    <button
      onClick={onSelect}
      onMouseEnter={() => setIsHovered(true)}
      onMouseLeave={() => setIsHovered(false)}
      className={cn(
        'glass-card-hover p-3.5 w-full text-left animate-fade-in transition-all',
        isSelected && 'ring-1 ring-horizon-500 bg-horizon-500/5'
      )}
      style={{ animationDelay: `${index * 30}ms` }}
    >
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-3.5 min-w-0">
          {/* Severity / Welfare color bar */}
          <div
            className={cn(
              'w-1.5 h-12 rounded-full flex-shrink-0',
              isWelfare
                ? 'bg-teal-400'
                : cn(
                    alert.severity === 'critical' && 'bg-red-500',
                    alert.severity === 'high' && 'bg-orange-500',
                    alert.severity === 'medium' && 'bg-amber-500',
                    alert.severity === 'low' && 'bg-blue-500',
                    alert.severity === 'info' && 'bg-slate-500',
                  ),
            )}
          />

          {/* Alert Thumbnail / 5s Mini-Clip Preview on Hover */}
          <AlertThumbnailPreview
            alert={alert}
            isParentHovered={isHovered}
            className="w-24 h-14 sm:w-28 sm:h-16 flex-shrink-0 shadow-xs"
          />

          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className={cn('text-sm font-semibold text-slate-100', !isPattern && 'capitalize')}>
                {formatAlertTypeLabel(alert.alert_type)}
              </span>
              {patStage ? (
                <StageBadge stage={patStage} size="xs" />
              ) : (
                <Badge variant={severityVariants[alert.severity] || 'info'}>
                  {alert.severity}
                </Badge>
              )}
            </div>
            <div className="flex items-center gap-3 mt-1.5 text-xs text-slate-400">
              <span className="font-medium text-slate-300">{getCameraName(alert.camera_id)}</span>
              <span className="text-slate-600">•</span>
              <span>{formatAlertScore(alert)}</span>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-3 flex-shrink-0">
          {alert.status !== 'new' && (
            <span className="text-xs text-slate-500">{statusConfig[alert.status]?.label}</span>
          )}
          <div className={cn('w-2 h-2 rounded-full', statusConfig[alert.status]?.color || 'bg-slate-500')} />
          <span className="text-xs text-slate-500 whitespace-nowrap">
            {formatTimeAgo(alert.created_at)}
          </span>
        </div>
      </div>
    </button>
  );
}

export default function Alerts() {
  const [searchParams] = useSearchParams();
  const [alertList, setAlertList] = useState<Alert[]>([]);
  const [cameraList, setCameraList] = useState<Camera[]>([]);
  const [selectedAlert, setSelectedAlert] = useState<Alert | null>(null);
  const [filter, setFilter] = useState<string>('');
  const [cameraFilter, setCameraFilter] = useState<number | undefined>(() => {
    const raw = searchParams.get('camera_id');
    const parsed = raw ? Number(raw) : NaN;
    return Number.isInteger(parsed) && parsed > 0 ? parsed : undefined;
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [videoFailedId, setVideoFailedId] = useState<number | null>(null);
  const [receipt, setReceipt] = useState<EvidenceReceipt | null>(null);
  const [receiptLoading, setReceiptLoading] = useState(false);
  const [cameraSiteMap, setCameraSiteMap] = useState<Record<number, number>>({});
  const [siteSopsMap, setSiteSopsMap] = useState<Record<number, { stages: Record<string, string>; footer: string }>>({});
  const [openIncidents, setOpenIncidents] = useState<Incident[]>([]);
  const [selectedIncidentId, setSelectedIncidentId] = useState<string>('');
  const [attachingIncident, setAttachingIncident] = useState(false);
  const [attachMessage, setAttachMessage] = useState<string | null>(null);

  const fetchAlerts = useCallback(async () => {
    setLoading(true);
    const params: { severity?: string; camera_id?: number; limit?: number } = { limit: 50 };
    if (filter) params.severity = filter;
    if (cameraFilter) params.camera_id = cameraFilter;
    try {
      const { data } = await alertsApi.list(params);
      setAlertList(data);
      setError(null);
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(detail || 'Failed to load alerts.');
    } finally {
      setLoading(false);
    }
  }, [filter, cameraFilter]);

  useEffect(() => {
    camerasApi.list().then(({ data }) => setCameraList(data)).catch(() => {});
    incidentsApi
      .list({ limit: 50 })
      .then(({ data }) => setOpenIncidents(data.items.filter((inc) => inc.status !== 'closed')))
      .catch(() => {});
    patternsApi
      .status()
      .then(({ data }) => {
        const nextMap: Record<number, number> = {};
        const siteIds = new Set<number>();
        for (const cam of data.cameras) {
          if (typeof cam.site_id === 'number') {
            nextMap[cam.camera_id] = cam.site_id;
            siteIds.add(cam.site_id);
          }
        }
        setCameraSiteMap(nextMap);
        for (const siteId of siteIds) {
          patternsApi
            .getSops(siteId)
            .then(({ data: sopData }) => {
              const stageTexts: Record<string, string> = {};
              for (const [stageKey, entry] of Object.entries(sopData.stages)) {
                if (entry?.text) stageTexts[stageKey] = entry.text;
              }
              setSiteSopsMap((prev) => ({
                ...prev,
                [siteId]: { stages: stageTexts, footer: sopData.footer || SOP_FOOTER },
              }));
            })
            .catch(() => {});
        }
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    const task = setTimeout(() => void fetchAlerts(), 0);
    return () => clearTimeout(task);
  }, [fetchAlerts]);

  const handleStatusUpdate = async (alertId: number, status: string) => {
    setError(null);
    try {
      await alertsApi.updateStatus(alertId, status);
      void fetchAlerts();
      if (selectedAlert?.id === alertId) {
        setSelectedAlert({ ...selectedAlert, status });
      }
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(detail || 'Failed to update alert status.');
    }
  };

  const getCameraName = (id: number | null) => (
    id === null
      ? 'Removed camera'
      : cameraList.find(c => c.id === id)?.name || `Camera ${id}`
  );

  const handleAttachToIncident = async () => {
    if (!selectedAlert || !selectedIncidentId) return;
    setAttachingIncident(true);
    setAttachMessage(null);
    try {
      await incidentsApi.addAlerts(Number(selectedIncidentId), [selectedAlert.id]);
      setAttachMessage('Alert attached to incident.');
      setSelectedIncidentId('');
    } catch {
      setAttachMessage('Could not attach alert to incident.');
    } finally {
      setAttachingIncident(false);
    }
  };

  const verifyEvidence = async () => {
    if (!selectedAlert) return;
    setReceiptLoading(true);
    setError(null);
    try {
      const { data } = await alertsApi.receipt(selectedAlert.id);
      setReceipt(data);
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(detail || 'Failed to verify evidence receipt.');
    } finally {
      setReceiptLoading(false);
    }
  };

  return (
    <div className="space-y-6 animate-fade-in">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-white">Alerts</h1>
          <p className="text-sm text-slate-400 mt-1">
            {alertList.length} alert{alertList.length !== 1 ? 's' : ''} found
          </p>
        </div>

        {/* Filters */}
        <div className="flex flex-wrap items-center gap-2">
          {/* Severity Filter */}
          {['', 'critical', 'high', 'medium', 'low'].map((sev) => (
            <button
              key={sev}
              onClick={() => setFilter(sev)}
              className={cn(
                'px-3 py-1.5 rounded-lg text-xs font-medium transition-all',
                filter === sev
                  ? 'bg-horizon-600/15 text-horizon-400 border border-horizon-500/20'
                  : 'btn-ghost text-slate-400'
              )}
            >
              {sev ? sev.charAt(0).toUpperCase() + sev.slice(1) : 'All'}
            </button>
          ))}

          {/* Camera Filter */}
          <select
            aria-label="Filter alerts by camera"
            value={cameraFilter ?? ''}
            onChange={(e) => setCameraFilter(e.target.value ? Number(e.target.value) : undefined)}
            className="input-field w-auto text-xs py-1.5"
          >
            <option value="">All Cameras</option>
            {cameraList.map(c => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>
        </div>
      </div>

      {error && (
        <div
          role="alert"
          className="rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-300 flex items-center gap-2"
        >
          <AlertTriangle className="w-4 h-4 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      {/* Content */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
        {/* Alert List */}
        <div className="xl:col-span-2 space-y-2">
          {loading ? (
            [...Array(5)].map((_, i) => <AlertItemSkeleton key={i} />)
          ) : alertList.length === 0 ? (
            <Card variant="glass" className="p-12 text-center">
              <Bell className="w-10 h-10 text-slate-600 mx-auto mb-3" />
              <p className="text-slate-400 font-medium">No alerts found</p>
              <p className="text-slate-500 text-sm mt-1">
                {filter ? 'Try changing your filters' : 'All clear — no alerts detected'}
              </p>
            </Card>
          ) : (
            alertList.map((alert, i) => (
              <AlertRowItem
                key={alert.id}
                alert={alert}
                isSelected={selectedAlert?.id === alert.id}
                onSelect={() => {
                  setReceipt(null);
                  setAttachMessage(null);
                  setVideoFailedId(null);
                  setError(null);
                  alertsApi.get(alert.id)
                    .then(({ data }) => setSelectedAlert(data))
                    .catch(() => setError('Failed to load alert details.'));
                }}
                getCameraName={getCameraName}
                index={i}
              />
            ))
          )}
        </div>

        {/* Detail Panel */}
        <div>
          {selectedAlert ? (
            <div className="glass-card overflow-hidden sticky top-6 animate-slide-in-right">
              {/* Video/Image */}
              <div className="aspect-video bg-slate-800/80 flex items-center justify-center overflow-hidden relative">
                {selectedAlert.clip_path && videoFailedId !== selectedAlert.id ? (
                  <video
                    src={selectedAlert.clip_path}
                    controls
                    autoPlay
                    muted
                    playsInline
                    onError={() => setVideoFailedId(selectedAlert.id)}
                    className="w-full h-full object-contain"
                  />
                ) : selectedAlert.thumbnail_path ? (
                  <img
                    src={selectedAlert.thumbnail_path}
                    alt={selectedAlert.alert_type}
                    className="w-full h-full object-contain"
                  />
                ) : (
                  <div className="text-center p-6">
                    <AlertTriangle className="w-8 h-8 text-slate-600 mx-auto mb-2" />
                    <p className="text-slate-500 text-sm">No clip or thumbnail recorded</p>
                  </div>
                )}
              </div>

              <div className="p-5 space-y-4">
                {(() => {
                  const selIsPattern = isPatternAlertType(selectedAlert.alert_type);
                  const selPatStage = patternStageForAlert(selectedAlert);
                  const siteId =
                    selectedAlert.camera_id !== null ? cameraSiteMap[selectedAlert.camera_id] : undefined;
                  const siteSop = siteId !== undefined ? siteSopsMap[siteId] : undefined;
                  const sopText = selPatStage
                    ? siteSop?.stages[selPatStage] ?? DEFAULT_SOPS[selPatStage]
                    : null;
                  const sopFooter = siteSop?.footer ?? SOP_FOOTER;
                  return (
                    <>
                      <div className="flex items-center justify-between gap-2">
                        <h3 className={cn('font-semibold text-lg text-white', !selIsPattern && 'capitalize')}>
                          {formatAlertTypeLabel(selectedAlert.alert_type)}
                        </h3>
                        {selPatStage ? (
                          <StageBadge stage={selPatStage} />
                        ) : (
                          <Badge variant={severityVariants[selectedAlert.severity] || 'info'}>
                            {selectedAlert.severity}
                          </Badge>
                        )}
                      </div>

                      <div className="grid grid-cols-2 gap-3 text-sm">
                        <div>
                          <p className="text-xs text-slate-500 mb-0.5">
                            {selIsPattern ? 'Event score' : 'Confidence'}
                          </p>
                          <p className="text-slate-200 font-medium">
                            {formatAlertScore(selectedAlert, { short: true })}
                          </p>
                        </div>
                        <div>
                          <p className="text-xs text-slate-500 mb-0.5">Status</p>
                          <div className="flex items-center gap-1.5">
                            <div className={cn('w-2 h-2 rounded-full', statusConfig[selectedAlert.status]?.color)} />
                            <span className="text-slate-200">{statusConfig[selectedAlert.status]?.label}</span>
                          </div>
                        </div>
                        <div>
                          <p className="text-xs text-slate-500 mb-0.5">Camera</p>
                          <p className="text-slate-200">{getCameraName(selectedAlert.camera_id)}</p>
                        </div>
                        <div>
                          <p className="text-xs text-slate-500 mb-0.5">Time</p>
                          <p className="text-slate-200">{new Date(selectedAlert.created_at).toLocaleString()}</p>
                        </div>
                      </div>

                      {selPatStage && sopText && (
                        <div className="rounded-lg border border-slate-700/60 bg-slate-900/50 p-3 space-y-2">
                          <p className="text-xs text-slate-200">{sopText}</p>
                          <p className="border-t border-slate-800 pt-1.5 text-[11px] text-amber-200/90">
                            {sopFooter}
                          </p>
                          <Link
                            to="/early-warning"
                            className="inline-flex items-center gap-1.5 text-xs font-medium text-horizon-400 hover:text-horizon-300"
                          >
                            <Activity className="h-3.5 w-3.5" aria-hidden="true" />
                            Open in Early Warning
                          </Link>
                        </div>
                      )}
                    </>
                  );
                })()}

                <div className="flex gap-2 pt-2 border-t border-slate-700/50">
                  <button
                    onClick={() => handleStatusUpdate(selectedAlert.id, 'reviewed')}
                    className="flex-1 btn-secondary text-xs flex items-center justify-center gap-1.5"
                  >
                    <Eye className="w-3.5 h-3.5" /> Reviewed
                  </button>
                  <button
                    onClick={() => handleStatusUpdate(selectedAlert.id, 'false_positive')}
                    className="flex-1 bg-amber-500/10 hover:bg-amber-500/20 text-amber-400 px-3 py-2 rounded-lg text-xs font-medium transition-all flex items-center justify-center gap-1.5"
                  >
                    <X className="w-3.5 h-3.5" /> False Positive
                  </button>
                </div>
                {openIncidents.length > 0 && (
                  <div className="rounded-lg border border-slate-700/60 bg-slate-900/30 p-3 space-y-2">
                    <label htmlFor="alert-attach-incident" className="flex items-center gap-1.5 text-xs font-medium text-slate-300">
                      <FileStack className="w-3.5 h-3.5 text-horizon-400" aria-hidden="true" />
                      Add to Incident
                    </label>
                    <div className="flex items-center gap-2">
                      <select
                        id="alert-attach-incident"
                        value={selectedIncidentId}
                        onChange={(e) => setSelectedIncidentId(e.target.value)}
                        className="input-field flex-1 py-1.5 text-xs"
                      >
                        <option value="">Select incident…</option>
                        {openIncidents.map((inc) => (
                          <option key={inc.id} value={inc.id}>
                            {inc.title} ({inc.status})
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        disabled={!selectedIncidentId || attachingIncident}
                        onClick={() => void handleAttachToIncident()}
                        className="btn-secondary text-xs py-1.5 px-3"
                      >
                        {attachingIncident ? 'Adding…' : 'Attach'}
                      </button>
                    </div>
                    {attachMessage && (
                      <p role="status" className="text-xs text-emerald-400">
                        {attachMessage}
                      </p>
                    )}
                  </div>
                )}

                {selectedAlert.clip_path && (
                  <div className="rounded-lg border border-slate-700/60 bg-slate-900/30 p-3">
                    <button
                      onClick={() => void verifyEvidence()}
                      disabled={receiptLoading}
                      className="text-xs text-horizon-400 flex items-center gap-1.5 hover:text-horizon-300 transition-colors"
                    >
                      {receiptLoading
                        ? <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        : <ShieldCheck className="w-3.5 h-3.5" />}
                      Verify evidence integrity
                    </button>
                    {receipt && (
                      <div className="mt-2">
                        <p className={cn('text-xs font-medium', receipt.verified ? 'text-emerald-400' : 'text-red-400')}>
                          {receipt.verified
                            ? 'Verified — evidence is unchanged'
                            : receipt.recorded_sha256
                              ? 'Integrity mismatch detected'
                              : 'Unverified — no hash was recorded when this clip was finalized'}
                        </p>
                        <p className="text-[10px] text-slate-600 font-mono mt-1 break-all">
                          SHA-256 {receipt.recorded_sha256 ?? receipt.observed_sha256}
                        </p>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          ) : (
            <Card variant="glass" className="p-8 text-center">
              <Bell className="w-8 h-8 text-slate-600 mx-auto mb-2" />
              <p className="text-slate-400 text-sm">Select an alert to view details</p>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
