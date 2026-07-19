import { useCallback, useEffect, useState } from 'react';
import { UserCheck, UserX, Plus, Trash2, Search, Shield, Eye } from 'lucide-react';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { StatCard } from '@/components/ui/StatCard';
import { formatTimeAgo } from '@/lib/utils';
import { faces, type KnownFace, type FaceLog, type FaceStats } from '@/lib/api';

const LABEL_COLORS: Record<string, 'critical' | 'high' | 'medium' | 'low' | 'info' | 'live'> = {
  banned: 'critical',
  vip: 'live',
  employee: 'info',
  visitor: 'medium',
  unknown: 'high',
};

export default function FaceRecognition() {
  const [knownFaces, setKnownFaces] = useState<KnownFace[]>([]);
  const [logs, setLogs] = useState<FaceLog[]>([]);
  const [stats, setStats] = useState<FaceStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [showForm, setShowForm] = useState(false);
  const [nameFilter, setNameFilter] = useState('');
  const [showRecognizedOnly, setShowRecognizedOnly] = useState(false);

  // Form
  const [newName, setNewName] = useState('');
  const [newLabel, setNewLabel] = useState('employee');
  const [newAlert, setNewAlert] = useState(false);
  const [newNotes, setNewNotes] = useState('');

  const loadData = useCallback(async () => {
    try {
      const [facesRes, logsRes, statsRes] = await Promise.all([
        faces.listKnown(),
        faces.log(),
        faces.stats(),
      ]);
      setKnownFaces(facesRes.data);
      setLogs(logsRes.data);
      setStats(statsRes.data);
    } finally {
      setLoading(false);
    }
  }, []);

  const loadLogs = useCallback(async () => {
    try {
      const [logsRes, statsRes] = await Promise.all([
        faces.log({ recognized_only: showRecognizedOnly, name: nameFilter || undefined }),
        faces.stats(),
      ]);
      setLogs(logsRes.data);
      setStats(statsRes.data);
    } catch { /* polling failure is non-critical */ }
  }, [nameFilter, showRecognizedOnly]);

  useEffect(() => {
    const initialLoad = setTimeout(() => void loadData(), 0);
    const interval = setInterval(() => void loadLogs(), 15000);
    return () => {
      clearTimeout(initialLoad);
      clearInterval(interval);
    };
  }, [loadData, loadLogs]);

  async function handleDelete(id: number) {
    await faces.deleteKnown(id);
    loadData();
  }

  async function handleToggleActive(face: KnownFace) {
    await faces.updateKnown(face.id, { is_active: !face.is_active });
    loadData();
  }

  if (loading) {
    return (
      <div className="space-y-6 animate-fade-in">
        <h1 className="text-2xl font-bold text-white">Face Recognition</h1>
        <p className="text-sm text-slate-400">Loading...</p>
      </div>
    );
  }

  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white">Face Recognition</h1>
          <p className="text-sm text-slate-400 mt-1">Identify known faces and track recognition events</p>
        </div>
        <button
          onClick={() => setShowForm(!showForm)}
          className="flex items-center gap-2 px-4 py-2 bg-horizon-500 text-white rounded-lg hover:bg-horizon-600 transition-colors text-sm font-medium"
        >
          <Plus className="w-4 h-4" />
          Add Face
        </button>
      </div>

      {/* Stats */}
      {stats && (
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
          <StatCard title="Known Faces" value={stats.total_known_faces} icon={UserCheck} color="blue" />
          <StatCard title="Active" value={stats.active_faces} icon={Eye} color="emerald" />
          <StatCard title="Banned" value={stats.banned_faces} icon={Shield} color="red" />
          <StatCard title="Detected Today" value={stats.detections_today} icon={Search} color="amber" />
          <StatCard title="Recognized" value={stats.recognized_today} icon={UserCheck} color="cyan" />
          <StatCard title="Unknown" value={stats.unknown_today} icon={UserX} color="violet" />
        </div>
      )}

      {/* Create Face - placeholder since real enrollment requires camera capture */}
      {showForm && (
        <Card variant="glass">
          <CardHeader>
            <CardTitle>Register New Face</CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-xs text-slate-500 mb-3">
              Face enrollment requires capturing a photo from a camera feed. The enrollment flow will
              detect the face, generate an embedding, and register it in the database.
            </p>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label className="block text-xs text-slate-400 mb-1">Name</label>
                <input
                  type="text"
                  value={newName}
                  onChange={e => setNewName(e.target.value)}
                  placeholder="Full name..."
                  className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
                />
              </div>
              <div>
                <label className="block text-xs text-slate-400 mb-1">Label</label>
                <select
                  value={newLabel}
                  onChange={e => setNewLabel(e.target.value)}
                  className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
                >
                  <option value="employee">Employee</option>
                  <option value="vip">VIP</option>
                  <option value="banned">Banned</option>
                  <option value="visitor">Visitor</option>
                </select>
              </div>
              <div>
                <label className="block text-xs text-slate-400 mb-1">Notes</label>
                <input
                  type="text"
                  value={newNotes}
                  onChange={e => setNewNotes(e.target.value)}
                  placeholder="Optional notes..."
                  className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
                />
              </div>
              <div className="flex items-end">
                <label className="flex items-center gap-2 text-sm text-slate-300">
                  <input
                    type="checkbox"
                    checked={newAlert}
                    onChange={e => setNewAlert(e.target.checked)}
                    className="rounded border-slate-600"
                  />
                  Alert on sight
                </label>
              </div>
            </div>
            <p className="text-xs text-yellow-400/70 mt-3">
              To complete enrollment, use the Face Recognition profile on a camera to capture the face embedding.
            </p>
            <button
              onClick={() => setShowForm(false)}
              className="mt-3 px-4 py-2 bg-slate-700 text-slate-300 rounded-lg text-sm hover:bg-slate-600"
            >
              Close
            </button>
          </CardContent>
        </Card>
      )}

      <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
        {/* Recognition Log */}
        <div className="xl:col-span-2 space-y-4">
          <div className="flex items-center gap-3">
            <div className="relative flex-1">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-slate-500" />
              <input
                type="text"
                placeholder="Filter by name..."
                value={nameFilter}
                onChange={e => setNameFilter(e.target.value)}
                className="w-full bg-slate-800 text-slate-200 rounded-lg pl-10 pr-3 py-2 text-sm border border-slate-700"
              />
            </div>
            <label className="flex items-center gap-2 text-xs text-slate-400 whitespace-nowrap">
              <input
                type="checkbox"
                checked={showRecognizedOnly}
                onChange={e => setShowRecognizedOnly(e.target.checked)}
                className="rounded border-slate-600"
              />
              Recognized only
            </label>
            <button onClick={loadLogs} className="px-3 py-2 bg-horizon-500 text-white rounded-lg text-xs hover:bg-horizon-600">
              Filter
            </button>
          </div>

          <Card variant="glass">
            <CardHeader>
              <CardTitle>Recognition Log</CardTitle>
            </CardHeader>
            <CardContent>
              {logs.length === 0 ? (
                <div className="text-center py-8">
                  <UserCheck className="w-10 h-10 text-slate-600 mx-auto mb-3" />
                  <p className="text-slate-400">No face detections recorded</p>
                  <p className="text-slate-500 text-sm mt-1">Enable a Face Recognition profile on a camera to start</p>
                </div>
              ) : (
                <div className="space-y-2">
                  {logs.map(log => (
                    <div key={log.id} className="flex items-center justify-between p-3 rounded-lg bg-slate-800/50">
                      <div className="flex items-center gap-3">
                        <div className={`p-2 rounded-lg ${log.is_recognized ? 'bg-emerald-500/10' : 'bg-red-500/10'}`}>
                          {log.is_recognized
                            ? <UserCheck className="w-4 h-4 text-emerald-400" />
                            : <UserX className="w-4 h-4 text-red-400" />
                          }
                        </div>
                        <div>
                          <div className="flex items-center gap-2">
                            <span className="text-sm font-medium text-slate-200">
                              {log.matched_name || 'Unknown Person'}
                            </span>
                            {log.matched_label && (
                              <Badge variant={LABEL_COLORS[log.matched_label] || 'info'}>
                                {log.matched_label}
                              </Badge>
                            )}
                          </div>
                          <p className="text-[11px] text-slate-500 mt-0.5">
                            Camera {log.camera_id} · {formatTimeAgo(log.created_at)} · {(log.confidence * 100).toFixed(0)}% match
                          </p>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>
        </div>

        {/* Known Faces List */}
        <div className="space-y-4">
          <h3 className="text-sm font-semibold text-slate-300 uppercase tracking-wider">Known Faces</h3>
          {knownFaces.length === 0 ? (
            <Card variant="glass">
              <CardContent>
                <div className="text-center py-6">
                  <UserCheck className="w-8 h-8 text-slate-600 mx-auto mb-2" />
                  <p className="text-slate-500 text-sm">No faces registered</p>
                </div>
              </CardContent>
            </Card>
          ) : (
            <div className="space-y-2">
              {knownFaces.map(face => (
                <Card key={face.id} variant="glass">
                  <CardContent>
                    <div className="flex items-center justify-between">
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <span className="text-sm font-medium text-slate-200 truncate">{face.name}</span>
                          <Badge variant={LABEL_COLORS[face.label] || 'info'}>{face.label}</Badge>
                          {!face.is_active && <Badge variant="offline">Inactive</Badge>}
                        </div>
                        {face.alert_on_sight && (
                          <p className="text-[10px] text-red-400 mt-0.5 flex items-center gap-1">
                            <Shield className="w-3 h-3" /> Alert on sight
                          </p>
                        )}
                        {face.notes && <p className="text-[11px] text-slate-500 mt-0.5 truncate">{face.notes}</p>}
                      </div>
                      <div className="flex items-center gap-1">
                        <button
                          onClick={() => handleToggleActive(face)}
                          className="p-1.5 rounded hover:bg-slate-700 text-slate-500 hover:text-slate-300"
                          title={face.is_active ? 'Deactivate' : 'Activate'}
                        >
                          <Eye className="w-4 h-4" />
                        </button>
                        <button
                          onClick={() => handleDelete(face.id)}
                          className="p-1.5 rounded hover:bg-red-500/10 text-slate-500 hover:text-red-400"
                        >
                          <Trash2 className="w-4 h-4" />
                        </button>
                      </div>
                    </div>
                  </CardContent>
                </Card>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
