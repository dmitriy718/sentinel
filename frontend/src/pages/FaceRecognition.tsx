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
  const [modelStatus, setModelStatus] = useState<{
    available: boolean;
    enabled: boolean;
    model: string;
    reason: string | null;
  } | null>(null);

  // Form
  const [newName, setNewName] = useState('');
  const [newLabel, setNewLabel] = useState('employee');
  const [newAlert, setNewAlert] = useState(false);
  const [newNotes, setNewNotes] = useState('');
  const [newPhoto, setNewPhoto] = useState<File | null>(null);
  const [formError, setFormError] = useState('');
  const [saving, setSaving] = useState(false);

  const loadData = useCallback(async () => {
    try {
      const [facesRes, logsRes, statsRes, statusRes] = await Promise.all([
        faces.listKnown(),
        faces.log(),
        faces.stats(),
        faces.status(),
      ]);
      setKnownFaces(facesRes.data);
      setLogs(logsRes.data);
      setStats(statsRes.data);
      setModelStatus(statusRes.data);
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

  async function handleEnrollment(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError('');
    if (!newPhoto || !newName.trim()) {
      setFormError('Choose one clear face photo and enter a name.');
      return;
    }
    if (newPhoto.size > 5 * 1024 * 1024) {
      setFormError('The enrollment photo must be 5 MB or smaller.');
      return;
    }

    setSaving(true);
    try {
      const imageData = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result));
        reader.onerror = () => reject(new Error('Could not read the selected photo.'));
        reader.readAsDataURL(newPhoto);
      });
      await faces.createKnown({
        name: newName.trim(),
        label: newLabel,
        image_b64: imageData,
        alert_on_sight: newAlert,
        notes: newNotes.trim() || undefined,
      });
      setNewName('');
      setNewLabel('employee');
      setNewAlert(false);
      setNewNotes('');
      setNewPhoto(null);
      setShowForm(false);
      await loadData();
    } catch (error) {
      const detail = (
        error as { response?: { data?: { detail?: string } } }
      ).response?.data?.detail;
      setFormError(detail || 'Face enrollment failed. Try a clear, front-facing photo.');
    } finally {
      setSaving(false);
    }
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

      {/* Face samples are converted to embeddings on the edge device. */}
      {showForm && (
        <Card variant="glass">
          <CardHeader>
            <CardTitle>Register New Face</CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-xs text-slate-500 mb-3">
              Select or take one clear, front-facing photo. Sentinel validates the image and
              creates the biometric template locally on this device.
            </p>
            {modelStatus && !modelStatus.available && (
              <div className="mb-3 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-300">
                Enrollment unavailable: {modelStatus.reason}
              </div>
            )}
            <form onSubmit={handleEnrollment}>
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Name</label>
                  <input
                    type="text"
                    value={newName}
                    onChange={e => setNewName(e.target.value)}
                    maxLength={100}
                    required
                    placeholder="Full name..."
                    className="w-full rounded-lg border border-slate-700 bg-slate-800 px-3 py-2 text-sm text-slate-200"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Label</label>
                  <select
                    value={newLabel}
                    onChange={e => setNewLabel(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-slate-800 px-3 py-2 text-sm text-slate-200"
                  >
                    <option value="employee">Employee</option>
                    <option value="vip">VIP</option>
                    <option value="banned">Banned</option>
                    <option value="visitor">Visitor</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Face photo</label>
                  <input
                    type="file"
                    accept="image/jpeg,image/png,image/webp"
                    capture="user"
                    required
                    onChange={event => setNewPhoto(event.target.files?.[0] || null)}
                    className="block w-full text-xs text-slate-400 file:mr-3 file:rounded-md file:border-0 file:bg-slate-700 file:px-3 file:py-2 file:text-slate-200 hover:file:bg-slate-600"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Notes</label>
                  <input
                    type="text"
                    value={newNotes}
                    onChange={e => setNewNotes(e.target.value)}
                    maxLength={1000}
                    placeholder="Optional notes..."
                    className="w-full rounded-lg border border-slate-700 bg-slate-800 px-3 py-2 text-sm text-slate-200"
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
              {formError && <p className="mt-3 text-xs text-red-400">{formError}</p>}
              <div className="mt-4 flex gap-2">
                <button
                  type="submit"
                  disabled={saving || modelStatus?.available !== true}
                  className="rounded-lg bg-horizon-500 px-4 py-2 text-sm text-white hover:bg-horizon-600 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {saving ? 'Registering…' : 'Register Face'}
                </button>
                <button
                  type="button"
                  onClick={() => setShowForm(false)}
                  className="rounded-lg bg-slate-700 px-4 py-2 text-sm text-slate-300 hover:bg-slate-600"
                >
                  Cancel
                </button>
              </div>
            </form>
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
