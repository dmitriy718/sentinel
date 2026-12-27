import { useEffect, useState } from 'react';
import { Clock, Plus, Trash2, ToggleLeft, ToggleRight, AlertTriangle, ShieldCheck } from 'lucide-react';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import {
  cameras as camerasApi,
  isPendingApproval,
  profiles as profilesApi,
  schedules as schedulesApi,
  type Camera,
  type CameraProfile,
  type ProfileSchedule,
} from '@/lib/api';

const DAY_LABELS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

export default function Schedules() {
  const [cameraList, setCameraList] = useState<Camera[]>([]);
  const [scheduleList, setScheduleList] = useState<ProfileSchedule[]>([]);
  const [profileMap, setProfileMap] = useState<Record<number, CameraProfile[]>>({});
  const [loading, setLoading] = useState(true);
  const [showForm, setShowForm] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pendingNotice, setPendingNotice] = useState<string | null>(null);

  // Form state
  const [selectedCamera, setSelectedCamera] = useState<number | ''>('');
  const [selectedProfile, setSelectedProfile] = useState<number | ''>('');
  const [startTime, setStartTime] = useState('08:00');
  const [endTime, setEndTime] = useState('18:00');
  const [selectedDays, setSelectedDays] = useState<number[]>([0, 1, 2, 3, 4]);

  useEffect(() => {
    loadData();
  }, []);

  async function loadData() {
    try {
      const [camRes, schedRes] = await Promise.all([
        camerasApi.list(),
        schedulesApi.list(),
      ]);
      setCameraList(camRes.data);
      setScheduleList(schedRes.data);
      setError(null);

      // Load profiles for each camera
      const pMap: Record<number, CameraProfile[]> = {};
      for (const cam of camRes.data) {
        const profRes = await profilesApi.list(cam.id);
        pMap[cam.id] = profRes.data;
      }
      setProfileMap(pMap);
    } catch {
      setError('Could not load schedules. Refresh to try again.');
    } finally {
      setLoading(false);
    }
  }

  async function handleCreate() {
    if (!selectedCamera || !selectedProfile) return;
    if (selectedDays.length === 0) {
      setError('Select at least one day of the week.');
      return;
    }
    if (startTime === endTime) {
      setError('Start time and end time must be different.');
      return;
    }
    setError(null);
    setPendingNotice(null);
    try {
      const res = await schedulesApi.create({
        profile_id: selectedProfile as number,
        camera_id: selectedCamera as number,
        start_time: startTime,
        end_time: endTime,
        days_of_week: selectedDays.join(','),
      });
      setShowForm(false);
      if (isPendingApproval(res)) {
        setPendingNotice('Schedule change sent for owner approval. See Settings → System → Footage Changes.');
        return;
      }
      void loadData();
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Could not create schedule.');
    }
  }

  async function handleToggle(schedule: ProfileSchedule) {
    setError(null);
    setPendingNotice(null);
    try {
      const res = await schedulesApi.update(schedule.id, { is_enabled: !schedule.is_enabled });
      if (isPendingApproval(res)) {
        setPendingNotice('Schedule update sent for owner approval. See Settings → System → Footage Changes.');
        return;
      }
      void loadData();
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Could not update schedule.');
    }
  }

  async function handleDelete(id: number) {
    setError(null);
    setPendingNotice(null);
    try {
      const res = await schedulesApi.delete(id);
      if (isPendingApproval(res)) {
        setPendingNotice('Schedule removal sent for owner approval. See Settings → System → Footage Changes.');
        return;
      }
      void loadData();
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Could not delete schedule.');
    }
  }

  function getProfileName(profileId: number): string {
    for (const profiles of Object.values(profileMap)) {
      const p = profiles.find(p => p.id === profileId);
      if (p) return p.name;
    }
    return `Profile ${profileId}`;
  }

  function getCameraName(cameraId: number): string {
    return cameraList.find(c => c.id === cameraId)?.name || `Camera ${cameraId}`;
  }

  function formatDays(daysStr: string): string {
    const days = daysStr
      .split(',')
      .map((s) => s.trim())
      .filter((s) => s.length > 0)
      .map(Number)
      .filter((n) => Number.isInteger(n) && n >= 0 && n <= 6);
    if (days.length === 0) return 'No days';
    if (days.length === 7) return 'Every day';
    if (days.length === 5 && !days.includes(5) && !days.includes(6)) return 'Weekdays';
    if (days.length === 2 && days.includes(5) && days.includes(6)) return 'Weekends';
    return days.map(d => DAY_LABELS[d]).join(', ');
  }

  if (loading) {
    return (
      <div className="space-y-6 animate-fade-in">
        <h1 className="text-2xl font-bold text-white">Scheduled Profiles</h1>
        <p className="text-sm text-slate-400">Loading...</p>
      </div>
    );
  }

  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white">Scheduled Profiles</h1>
          <p className="text-sm text-slate-400 mt-1">Automatically switch detection profiles by time and day</p>
        </div>
        <button
          type="button"
          onClick={() => setShowForm(!showForm)}
          className="flex items-center gap-2 px-4 py-2 bg-horizon-500 text-slate-950 rounded-lg hover:bg-horizon-400 transition-colors text-sm font-semibold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-amber-400"
        >
          <Plus className="w-4 h-4" />
          Add Schedule
        </button>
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

      {pendingNotice && (
        <div
          role="status"
          className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-200 flex items-center gap-2"
        >
          <ShieldCheck className="w-4 h-4 shrink-0 text-amber-300" aria-hidden="true" />
          <span>{pendingNotice}</span>
        </div>
      )}

      {/* Create Form */}
      {showForm && (
        <Card variant="glass">
          <CardHeader>
            <CardTitle>New Schedule Rule</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label htmlFor="schedule-camera" className="block text-xs text-slate-400 mb-1">Camera</label>
                <select
                  id="schedule-camera"
                  value={selectedCamera}
                  onChange={e => { setSelectedCamera(Number(e.target.value)); setSelectedProfile(''); }}
                  className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
                >
                  <option value="">Select camera...</option>
                  {cameraList.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
                </select>
              </div>
              <div>
                <label htmlFor="schedule-profile" className="block text-xs text-slate-400 mb-1">Profile</label>
                <select
                  id="schedule-profile"
                  value={selectedProfile}
                  onChange={e => setSelectedProfile(Number(e.target.value))}
                  className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
                  disabled={!selectedCamera}
                >
                  <option value="">Select profile...</option>
                  {(profileMap[selectedCamera as number] || []).map(p => (
                    <option key={p.id} value={p.id}>{p.name}</option>
                  ))}
                </select>
              </div>
              <div>
                <label htmlFor="schedule-start-time" className="block text-xs text-slate-400 mb-1">Start Time</label>
                <input
                  id="schedule-start-time"
                  type="time"
                  value={startTime}
                  onChange={e => setStartTime(e.target.value)}
                  className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
                />
              </div>
              <div>
                <label htmlFor="schedule-end-time" className="block text-xs text-slate-400 mb-1">End Time</label>
                <input
                  id="schedule-end-time"
                  type="time"
                  value={endTime}
                  onChange={e => setEndTime(e.target.value)}
                  className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
                />
              </div>
              <div className="md:col-span-2">
                <p className="block text-xs text-slate-400 mb-2">Days</p>
                <div className="flex flex-wrap gap-2" role="group" aria-label="Days of week">
                  {DAY_LABELS.map((label, idx) => (
                    <button
                      type="button"
                      key={idx}
                      aria-pressed={selectedDays.includes(idx)}
                      onClick={() => setSelectedDays(prev =>
                        prev.includes(idx) ? prev.filter(d => d !== idx) : [...prev, idx]
                      )}
                      className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                        selectedDays.includes(idx)
                          ? 'bg-horizon-500/20 text-horizon-400 border border-horizon-500/30'
                          : 'bg-slate-800 text-slate-400 border border-slate-700'
                      }`}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
            </div>
            <div className="flex gap-3 mt-4">
              <button
                type="button"
                onClick={handleCreate}
                disabled={!selectedCamera || !selectedProfile || selectedDays.length === 0 || startTime === endTime}
                className="px-4 py-2 bg-horizon-500 text-slate-950 rounded-lg hover:bg-horizon-400 transition-colors text-sm font-semibold disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-amber-400"
              >
                Create Schedule
              </button>
              <button
                onClick={() => setShowForm(false)}
                className="px-4 py-2 bg-slate-700 text-slate-300 rounded-lg hover:bg-slate-600 transition-colors text-sm"
              >
                Cancel
              </button>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Schedule List */}
      {scheduleList.length === 0 ? (
        <Card variant="glass">
          <CardContent>
            <div className="text-center py-12">
              <Clock className="w-10 h-10 text-slate-600 mx-auto mb-3" />
              <p className="text-slate-400 font-medium">No schedules configured</p>
              <p className="text-slate-500 text-sm mt-1">Add a schedule to auto-switch profiles by time</p>
            </div>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-3">
          {scheduleList.map(schedule => (
            <Card key={schedule.id} variant="glass">
              <CardContent>
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-4">
                    <div className="p-2 rounded-lg bg-slate-700/50">
                      <Clock className="w-5 h-5 text-horizon-400" />
                    </div>
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-medium text-slate-200">
                          {getProfileName(schedule.profile_id)}
                        </span>
                        <Badge variant={schedule.is_enabled ? 'live' : 'offline'}>
                          {schedule.is_enabled ? 'Active' : 'Disabled'}
                        </Badge>
                      </div>
                      <div className="flex items-center gap-3 mt-1 text-xs text-slate-500">
                        <span>{getCameraName(schedule.camera_id)}</span>
                        <span>{schedule.start_time} – {schedule.end_time}</span>
                        <span>{formatDays(schedule.days_of_week)}</span>
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => handleToggle(schedule)}
                      className="p-2 rounded-lg hover:bg-slate-700/50 transition-colors text-slate-400 hover:text-slate-200"
                      title={schedule.is_enabled ? 'Disable' : 'Enable'}
                      aria-label={`${schedule.is_enabled ? 'Disable' : 'Enable'} schedule for ${getProfileName(schedule.profile_id)}`}
                    >
                      {schedule.is_enabled
                        ? <ToggleRight className="w-5 h-5 text-emerald-400" aria-hidden="true" />
                        : <ToggleLeft className="w-5 h-5" aria-hidden="true" />
                      }
                    </button>
                    <button
                      type="button"
                      onClick={() => handleDelete(schedule.id)}
                      aria-label={`Delete schedule for ${getProfileName(schedule.profile_id)}`}
                      className="p-2 rounded-lg hover:bg-red-500/10 transition-colors text-slate-500 hover:text-red-400"
                    >
                      <Trash2 className="w-4 h-4" aria-hidden="true" />
                    </button>
                  </div>
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}
