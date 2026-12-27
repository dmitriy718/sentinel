import { useCallback, useEffect, useState } from 'react';
import { Activity, FileStack, Plus, ChevronRight, AlertTriangle, Clock, X, Link2, Download } from 'lucide-react';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import StageBadge from '@/components/patterns/StageBadge';
import { useToast } from '@/components/ToastContext';
import {
  formatAlertScore,
  formatAlertTypeLabel,
  isPatternAlertType,
  patternStageForAlert,
} from '@/lib/patterns';
import { cn, formatTimeAgo } from '@/lib/utils';
import {
  alerts as alertsApi,
  incidents as incidentsApi,
  type Alert,
  type Incident,
  type IncidentDetail,
} from '@/lib/api';

const STATUS_COLORS: Record<string, 'live' | 'high' | 'medium' | 'offline'> = {
  open: 'high',
  investigating: 'medium',
  closed: 'offline',
};

export default function Incidents() {
  const { addToast } = useToast();
  const [incidentList, setIncidentList] = useState<Incident[]>([]);
  const [selectedIncident, setSelectedIncident] = useState<IncidentDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [showForm, setShowForm] = useState(false);
  const [newTitle, setNewTitle] = useState('');
  const [newDescription, setNewDescription] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [showAttachPicker, setShowAttachPicker] = useState(false);
  const [candidateAlerts, setCandidateAlerts] = useState<Alert[]>([]);
  const [selectedAlertIds, setSelectedAlertIds] = useState<number[]>([]);
  const [attaching, setAttaching] = useState(false);
  const [exporting, setExporting] = useState(false);

  const loadIncidents = useCallback(async () => {
    setLoading(true);
    try {
      const res = await incidentsApi.list(statusFilter ? { status: statusFilter } : {});
      setIncidentList(res.data.items);
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      addToast(e.response?.data?.detail || e.message || 'Failed to load incidents', 'error');
    } finally {
      setLoading(false);
    }
  }, [addToast, statusFilter]);

  useEffect(() => {
    const task = setTimeout(() => void loadIncidents(), 0);
    return () => clearTimeout(task);
  }, [loadIncidents]);

  async function handleCreate() {
    if (!newTitle.trim()) return;
    try {
      await incidentsApi.create({ title: newTitle, description: newDescription || undefined });
      addToast('Incident created', 'success');
      setShowForm(false);
      setNewTitle('');
      setNewDescription('');
      loadIncidents();
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      addToast(e.response?.data?.detail || e.message || 'Failed to create incident', 'error');
    }
  }

  async function viewIncident(id: number) {
    try {
      const res = await incidentsApi.get(id);
      setSelectedIncident(res.data);
      setShowAttachPicker(false);
      setSelectedAlertIds([]);
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      addToast(e.response?.data?.detail || e.message || 'Failed to load incident', 'error');
    }
  }

  async function openAttachPicker() {
    setShowAttachPicker((open) => !open);
    setSelectedAlertIds([]);
    try {
      const { data } = await alertsApi.list({ limit: 50 });
      setCandidateAlerts(data);
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      addToast(e.response?.data?.detail || e.message || 'Failed to load alerts', 'error');
      setCandidateAlerts([]);
    }
  }

  async function handleExportCsv() {
    setExporting(true);
    try {
      const { data } = await incidentsApi.exportCsv();
      const blob = data instanceof Blob ? data : new Blob([data], { type: 'text/csv;charset=utf-8;' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `incidents_export_${new Date().toISOString().slice(0, 10)}.csv`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      addToast(e.response?.data?.detail || e.message || 'Failed to export incidents CSV', 'error');
    } finally {
      setExporting(false);
    }
  }

  async function handleAttachAlerts() {
    if (!selectedIncident || selectedAlertIds.length === 0) return;
    setAttaching(true);
    try {
      await incidentsApi.addAlerts(selectedIncident.id, selectedAlertIds);
      addToast(`Attached ${selectedAlertIds.length} alert${selectedAlertIds.length === 1 ? '' : 's'}`, 'success');
      setShowAttachPicker(false);
      setSelectedAlertIds([]);
      await viewIncident(selectedIncident.id);
      void loadIncidents();
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      addToast(e.response?.data?.detail || e.message || 'Failed to attach alerts', 'error');
    } finally {
      setAttaching(false);
    }
  }

  async function updateStatus(id: number, status: string) {
    try {
      await incidentsApi.update(id, { status });
      addToast(`Incident ${status === 'closed' ? 'closed' : status === 'open' ? 'reopened' : 'updated'}`, 'success');
      loadIncidents();
      if (selectedIncident?.id === id) {
        viewIncident(id);
      }
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      addToast(e.response?.data?.detail || e.message || 'Failed to update incident', 'error');
    }
  }

  const severityBadge = (severity: string) => {
    const map: Record<string, 'critical' | 'high' | 'medium' | 'low'> = {
      critical: 'critical', high: 'high', medium: 'medium', low: 'low',
    };
    return map[severity] || 'low';
  };

  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-white">Incidents</h1>
          <p className="text-sm text-slate-400 mt-1">Group related alerts into investigation timelines</p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <select
            aria-label="Filter incidents by status"
            value={statusFilter}
            onChange={e => setStatusFilter(e.target.value)}
            className="bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
          >
            <option value="">All Statuses</option>
            <option value="open">Open</option>
            <option value="investigating">Investigating</option>
            <option value="closed">Closed</option>
          </select>
          <button
            type="button"
            disabled={exporting}
            onClick={() => void handleExportCsv()}
            className="btn-secondary flex items-center gap-2 py-2 text-sm disabled:opacity-50"
          >
            <Download className="w-4 h-4" aria-hidden="true" />
            {exporting ? 'Exporting…' : 'Export CSV'}
          </button>
          <button
            type="button"
            onClick={() => setShowForm(true)}
            className="flex items-center gap-2 px-4 py-2 bg-horizon-500 text-slate-950 rounded-lg hover:bg-horizon-400 transition-colors text-sm font-semibold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-amber-400"
          >
            <Plus className="w-4 h-4" aria-hidden="true" />
            New Incident
          </button>
        </div>
      </div>

      {/* Create Form */}
      {showForm && (
        <Card variant="glass">
          <CardHeader>
            <CardTitle>Create Incident</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="space-y-3">
              <input
                type="text"
                aria-label="Incident title"
                placeholder="Incident title..."
                value={newTitle}
                onChange={e => setNewTitle(e.target.value)}
                className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
              />
              <textarea
                aria-label="Incident description"
                placeholder="Description (optional)..."
                value={newDescription}
                onChange={e => setNewDescription(e.target.value)}
                className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700 h-20 resize-none"
              />
              <div className="flex gap-3">
                <button
                  type="button"
                  onClick={handleCreate}
                  className="px-4 py-2 bg-horizon-500 text-slate-950 rounded-lg text-sm font-semibold hover:bg-horizon-400 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-amber-400"
                >
                  Create
                </button>
                <button onClick={() => setShowForm(false)} className="px-4 py-2 bg-slate-700 text-slate-300 rounded-lg text-sm hover:bg-slate-600">
                  Cancel
                </button>
              </div>
            </div>
          </CardContent>
        </Card>
      )}

      <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
        {/* Incident List */}
        <div className="xl:col-span-2 space-y-3">
          {loading ? (
            <p className="text-slate-500 text-sm">Loading...</p>
          ) : incidentList.length === 0 ? (
            <Card variant="glass">
              <CardContent>
                <div className="text-center py-12">
                  <FileStack className="w-10 h-10 text-slate-600 mx-auto mb-3" />
                  <p className="text-slate-400 font-medium">No incidents</p>
                  <p className="text-slate-500 text-sm mt-1">Create an incident to group related alerts</p>
                </div>
              </CardContent>
            </Card>
          ) : (
            incidentList.map(incident => (
              <button
                key={incident.id}
                onClick={() => viewIncident(incident.id)}
                className={`w-full text-left glass-card-hover p-4 ${selectedIncident?.id === incident.id ? 'border-horizon-500/30' : ''}`}
              >
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-3 min-w-0">
                    <FileStack className="w-5 h-5 text-slate-500 flex-shrink-0" />
                    <div className="min-w-0">
                      <p className="text-sm font-medium text-slate-200 truncate">{incident.title}</p>
                      <div className="flex items-center gap-3 mt-1 text-xs text-slate-500">
                        <span>{incident.alert_count} alerts</span>
                        <span>{formatTimeAgo(incident.created_at)}</span>
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <Badge variant={severityBadge(incident.severity)}>{incident.severity}</Badge>
                    <Badge variant={STATUS_COLORS[incident.status] || 'offline'}>{incident.status}</Badge>
                    <ChevronRight className="w-4 h-4 text-slate-600" />
                  </div>
                </div>
              </button>
            ))
          )}
        </div>

        {/* Incident Detail */}
        <div>
          {selectedIncident ? (
            <Card variant="glass">
              <CardHeader>
                <div className="flex items-center justify-between">
                  <CardTitle className="text-base">{selectedIncident.title}</CardTitle>
                  <button
                    type="button"
                    aria-label="Close incident details"
                    onClick={() => setSelectedIncident(null)}
                    className="p-1 rounded hover:bg-slate-700"
                  >
                    <X className="w-4 h-4 text-slate-500" aria-hidden="true" />
                  </button>
                </div>
              </CardHeader>
              <CardContent>
                <div className="space-y-4">
                  {selectedIncident.description && (
                    <p className="text-sm text-slate-400">{selectedIncident.description}</p>
                  )}

                  <div className="flex items-center gap-2">
                    <Badge variant={severityBadge(selectedIncident.severity)}>{selectedIncident.severity}</Badge>
                    <Badge variant={STATUS_COLORS[selectedIncident.status] || 'offline'}>{selectedIncident.status}</Badge>
                  </div>

                  {/* Status Actions */}
                  <div className="flex gap-2">
                    {selectedIncident.status !== 'investigating' && (
                      <button
                        onClick={() => updateStatus(selectedIncident.id, 'investigating')}
                        className="px-3 py-1.5 text-xs bg-yellow-500/10 text-yellow-400 rounded-lg hover:bg-yellow-500/20"
                      >
                        Investigate
                      </button>
                    )}
                    {selectedIncident.status !== 'closed' && (
                      <button
                        onClick={() => updateStatus(selectedIncident.id, 'closed')}
                        className="px-3 py-1.5 text-xs bg-slate-700 text-slate-300 rounded-lg hover:bg-slate-600"
                      >
                        Close
                      </button>
                    )}
                    {selectedIncident.status === 'closed' && (
                      <button
                        onClick={() => updateStatus(selectedIncident.id, 'open')}
                        className="px-3 py-1.5 text-xs bg-blue-500/10 text-blue-400 rounded-lg hover:bg-blue-500/20"
                      >
                        Reopen
                      </button>
                    )}
                  </div>

                  {/* Alert Timeline & Attach Alerts */}
                  <div>
                    <div className="flex items-center justify-between mb-2">
                      <h4 className="text-xs text-slate-400 uppercase tracking-wider">Alert Timeline</h4>
                      <button
                        type="button"
                        onClick={() => void openAttachPicker()}
                        className="inline-flex items-center gap-1 rounded-md bg-slate-800 px-2.5 py-1 text-xs font-medium text-horizon-400 hover:bg-slate-700"
                      >
                        <Link2 className="w-3 h-3" aria-hidden="true" />
                        Attach Alerts
                      </button>
                    </div>

                    {showAttachPicker && (
                      <div className="mb-3 rounded-lg border border-slate-700 bg-slate-900/60 p-3 space-y-2">
                        <p className="text-xs font-medium text-slate-300">Select alerts to attach</p>
                        {(() => {
                          const linked = new Set(selectedIncident.alerts.map((a) => a.id));
                          const available = candidateAlerts.filter((a) => !linked.has(a.id));
                          if (available.length === 0) {
                            return <p className="text-xs text-slate-400">No unlinked recent alerts available.</p>;
                          }
                          return (
                            <>
                              <div className="max-h-40 overflow-y-auto space-y-1.5">
                                {available.map((cand) => {
                                  const checked = selectedAlertIds.includes(cand.id);
                                  return (
                                    <label
                                      key={cand.id}
                                      className="flex items-center gap-2 rounded bg-slate-800/60 px-2 py-1.5 text-xs text-slate-200 cursor-pointer"
                                    >
                                      <input
                                        type="checkbox"
                                        checked={checked}
                                        onChange={(e) =>
                                          setSelectedAlertIds((prev) =>
                                            e.target.checked
                                              ? [...prev, cand.id]
                                              : prev.filter((id) => id !== cand.id),
                                          )
                                        }
                                        className="rounded border-slate-600 bg-slate-900 text-horizon-500"
                                      />
                                      <span className="truncate flex-1">{formatAlertTypeLabel(cand.alert_type)}</span>
                                      <span className="text-[10px] text-slate-400 font-mono">
                                        {formatAlertScore(cand, { short: true })}
                                      </span>
                                    </label>
                                  );
                                })}
                              </div>
                              <div className="flex justify-end gap-2 pt-1">
                                <button
                                  type="button"
                                  onClick={() => setShowAttachPicker(false)}
                                  className="btn-ghost text-xs py-1 px-2"
                                >
                                  Cancel
                                </button>
                                <button
                                  type="button"
                                  disabled={selectedAlertIds.length === 0 || attaching}
                                  onClick={() => void handleAttachAlerts()}
                                  className="btn-primary text-xs py-1 px-3"
                                >
                                  {attaching ? 'Attaching…' : 'Attach Selected'}
                                </button>
                              </div>
                            </>
                          );
                        })()}
                      </div>
                    )}

                    {selectedIncident.alerts.length === 0 ? (
                      <p className="text-xs text-slate-400">No alerts linked yet</p>
                    ) : (
                      <div className="space-y-2">
                        {selectedIncident.alerts.map(alert => {
                          const isPattern = isPatternAlertType(alert.alert_type);
                          const patStage = patternStageForAlert(alert);
                          return (
                            <div key={alert.id} className="flex items-start gap-3 p-2 rounded-lg bg-slate-800/50">
                              <div className="mt-0.5">
                                {patStage === 'welfare' ? (
                                  <Activity className="w-3.5 h-3.5 text-teal-300" aria-hidden="true" />
                                ) : (
                                  <AlertTriangle className="w-3.5 h-3.5 text-slate-400" aria-hidden="true" />
                                )}
                              </div>
                              <div className="min-w-0 flex-1">
                                <div className="flex flex-wrap items-center gap-2">
                                  <span className={cn('text-xs font-medium text-slate-300', !isPattern && 'capitalize')}>
                                    {formatAlertTypeLabel(alert.alert_type)}
                                  </span>
                                  {patStage ? (
                                    <StageBadge stage={patStage} size="xs" />
                                  ) : (
                                    <Badge variant={severityBadge(alert.severity)}>{alert.severity}</Badge>
                                  )}
                                </div>
                                <div className="flex items-center gap-2 mt-0.5 text-[10px] text-slate-400">
                                  <Clock className="w-3 h-3" aria-hidden="true" />
                                  <span>{formatTimeAgo(alert.created_at)}</span>
                                  <span>{formatAlertScore(alert)}</span>
                                </div>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                </div>
              </CardContent>
            </Card>
          ) : (
            <Card variant="glass">
              <CardContent>
                <div className="text-center py-8">
                  <FileStack className="w-8 h-8 text-slate-600 mx-auto mb-2" />
                  <p className="text-sm text-slate-500">Select an incident to view details</p>
                </div>
              </CardContent>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
