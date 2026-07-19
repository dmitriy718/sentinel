import { useCallback, useEffect, useState } from 'react';
import { FileStack, Plus, ChevronRight, AlertTriangle, Clock, X } from 'lucide-react';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { useToast } from '@/components/ToastContext';
import { formatTimeAgo } from '@/lib/utils';
import { incidents as incidentsApi, type Incident, type IncidentDetail } from '@/lib/api';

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
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      addToast(e.response?.data?.detail || e.message || 'Failed to load incident', 'error');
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
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white">Incidents</h1>
          <p className="text-sm text-slate-400 mt-1">Group related alerts into investigation timelines</p>
        </div>
        <div className="flex items-center gap-3">
          <select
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
            onClick={() => setShowForm(true)}
            className="flex items-center gap-2 px-4 py-2 bg-horizon-500 text-white rounded-lg hover:bg-horizon-600 transition-colors text-sm font-medium"
          >
            <Plus className="w-4 h-4" />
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
                placeholder="Incident title..."
                value={newTitle}
                onChange={e => setNewTitle(e.target.value)}
                className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
              />
              <textarea
                placeholder="Description (optional)..."
                value={newDescription}
                onChange={e => setNewDescription(e.target.value)}
                className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700 h-20 resize-none"
              />
              <div className="flex gap-3">
                <button onClick={handleCreate} className="px-4 py-2 bg-horizon-500 text-white rounded-lg text-sm font-medium hover:bg-horizon-600">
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
                    onClick={() => setSelectedIncident(null)}
                    className="p-1 rounded hover:bg-slate-700"
                  >
                    <X className="w-4 h-4 text-slate-500" />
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

                  {/* Alert Timeline */}
                  <div>
                    <h4 className="text-xs text-slate-500 uppercase tracking-wider mb-2">Alert Timeline</h4>
                    {selectedIncident.alerts.length === 0 ? (
                      <p className="text-xs text-slate-500">No alerts linked yet</p>
                    ) : (
                      <div className="space-y-2">
                        {selectedIncident.alerts.map(alert => (
                          <div key={alert.id} className="flex items-start gap-3 p-2 rounded-lg bg-slate-800/50">
                            <div className="mt-0.5">
                              <AlertTriangle className="w-3.5 h-3.5 text-slate-500" />
                            </div>
                            <div className="min-w-0 flex-1">
                              <div className="flex items-center gap-2">
                                <span className="text-xs font-medium text-slate-300">
                                  {alert.alert_type.replace(/_/g, ' ')}
                                </span>
                                <Badge variant={severityBadge(alert.severity)}>{alert.severity}</Badge>
                              </div>
                              <div className="flex items-center gap-2 mt-0.5 text-[10px] text-slate-500">
                                <Clock className="w-3 h-3" />
                                <span>{formatTimeAgo(alert.created_at)}</span>
                                <span>{(alert.confidence * 100).toFixed(0)}% conf</span>
                              </div>
                            </div>
                          </div>
                        ))}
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
