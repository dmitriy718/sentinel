import { useEffect, useState } from 'react';
import { Keyboard, Plus, Trash2, ToggleLeft, ToggleRight, AlertTriangle } from 'lucide-react';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { useOptionalToast } from '@/components/ToastContext';
import { cameras as camerasApi, profiles as profilesApi, hotkeys as hotkeysApi, type Camera, type CameraProfile, type HotkeyBinding } from '@/lib/api';

const SUGGESTED_COMBOS = [
  'ctrl+f1', 'ctrl+f2', 'ctrl+f3', 'ctrl+f4', 'ctrl+f5', 'ctrl+f6',
  'ctrl+f7', 'ctrl+f8', 'ctrl+f9', 'ctrl+f10', 'ctrl+f11', 'ctrl+f12',
  'ctrl+shift+1', 'ctrl+shift+2', 'ctrl+shift+3',
  'alt+1', 'alt+2', 'alt+3',
];

export default function Hotkeys() {
  const toast = useOptionalToast();
  const [cameraList, setCameraList] = useState<Camera[]>([]);
  const [hotkeyList, setHotkeyList] = useState<HotkeyBinding[]>([]);
  const [profileMap, setProfileMap] = useState<Record<number, CameraProfile[]>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showForm, setShowForm] = useState(false);
  const [recording, setRecording] = useState(false);

  // Form state
  const [name, setName] = useState('');
  const [keyCombo, setKeyCombo] = useState('');
  const [selectedCamera, setSelectedCamera] = useState<number | ''>('');
  const [selectedProfile, setSelectedProfile] = useState<number | ''>('');

  useEffect(() => { loadData(); }, []);

  async function loadData() {
    try {
      const [camRes, hkRes] = await Promise.all([
        camerasApi.list(),
        hotkeysApi.list(),
      ]);
      setCameraList(camRes.data);
      setHotkeyList(hkRes.data);

      const pMap: Record<number, CameraProfile[]> = {};
      for (const cam of camRes.data) {
        const profRes = await profilesApi.list(cam.id);
        pMap[cam.id] = profRes.data;
      }
      setProfileMap(pMap);
      setError(null);
    } catch {
      setError('Could not load hotkey profiles. Refresh to try again.');
    } finally {
      setLoading(false);
    }
  }

  async function handleCreate() {
    if (!name.trim() || !keyCombo || !selectedCamera || !selectedProfile) return;
    try {
      await hotkeysApi.create({
        name, key_combo: keyCombo,
        camera_id: selectedCamera as number,
        profile_id: selectedProfile as number,
      });
      setShowForm(false);
      setName(''); setKeyCombo(''); setSelectedCamera(''); setSelectedProfile('');
      await loadData();
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast?.addToast(detail || 'Failed to create hotkey binding', 'error');
    }
  }

  async function handleToggle(hotkey: HotkeyBinding) {
    try {
      await hotkeysApi.update(hotkey.id, { is_enabled: !hotkey.is_enabled });
      await loadData();
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast?.addToast(detail || 'Failed to update hotkey binding', 'error');
    }
  }

  async function handleDelete(id: number) {
    try {
      await hotkeysApi.delete(id);
      await loadData();
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast?.addToast(detail || 'Failed to delete hotkey binding', 'error');
    }
  }

  function handleRecordKey(e: React.KeyboardEvent) {
    e.preventDefault();
    const parts: string[] = [];
    if (e.ctrlKey || e.metaKey) parts.push('ctrl');
    if (e.altKey) parts.push('alt');
    if (e.shiftKey) parts.push('shift');
    if (parts.length === 0) return;
    parts.push(e.key.toLowerCase());
    setKeyCombo(parts.join('+'));
    setRecording(false);
  }

  function getCameraName(id: number) {
    return cameraList.find(c => c.id === id)?.name || `Camera ${id}`;
  }

  function getProfileName(profileId: number) {
    for (const profiles of Object.values(profileMap)) {
      const p = profiles.find(p => p.id === profileId);
      if (p) return p.name;
    }
    return `Profile ${profileId}`;
  }

  if (loading) {
    return (
      <div className="space-y-6 animate-fade-in">
        <h1 className="text-2xl font-bold text-white">Hotkey Profiles</h1>
        <p className="text-sm text-slate-400">Loading...</p>
      </div>
    );
  }

  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white">Hotkey Profiles</h1>
          <p className="text-sm text-slate-400 mt-1">Switch camera profiles instantly with keyboard shortcuts</p>
        </div>
        <button
          type="button"
          onClick={() => setShowForm(!showForm)}
          className="flex items-center gap-2 px-4 py-2 bg-horizon-500 text-slate-950 rounded-lg hover:bg-horizon-400 transition-colors text-sm font-semibold focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-amber-400"
        >
          <Plus className="w-4 h-4" aria-hidden="true" />
          Add Hotkey
        </button>
      </div>

      {error && (
        <div role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-300 flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      {/* Create Form */}
      {showForm && (
        <Card variant="glass">
          <CardHeader>
            <CardTitle>New Hotkey Binding</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label htmlFor="hotkey-name" className="block text-xs text-slate-400 mb-1">Name</label>
                <input
                  id="hotkey-name"
                  type="text"
                  placeholder="e.g., Lock Office"
                  value={name}
                  onChange={e => setName(e.target.value)}
                  className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
                />
              </div>
              <div>
                <label htmlFor="hotkey-combo" className="block text-xs text-slate-400 mb-1">Key Combo</label>
                {recording ? (
                  <input
                    id="hotkey-combo"
                    autoFocus
                    placeholder="Press your key combo now..."
                    onKeyDown={handleRecordKey}
                    onBlur={() => setRecording(false)}
                    className="w-full bg-amber-900/30 text-amber-300 rounded-lg px-3 py-2 text-sm border border-amber-500/50 animate-pulse"
                    readOnly
                  />
                ) : (
                  <div className="flex gap-2">
                    <select
                      id="hotkey-combo"
                      value={keyCombo}
                      onChange={e => setKeyCombo(e.target.value)}
                      className="flex-1 bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
                    >
                      <option value="">Select or record...</option>
                      {SUGGESTED_COMBOS.map(c => (
                        <option key={c} value={c}>{c}</option>
                      ))}
                    </select>
                    <button
                      type="button"
                      onClick={() => setRecording(true)}
                      className="px-3 py-2 bg-slate-700 text-slate-300 rounded-lg text-xs hover:bg-slate-600"
                    >
                      Record
                    </button>
                  </div>
                )}
              </div>
              <div>
                <label htmlFor="hotkey-camera" className="block text-xs text-slate-400 mb-1">Camera</label>
                <select
                  id="hotkey-camera"
                  value={selectedCamera}
                  onChange={e => { setSelectedCamera(Number(e.target.value)); setSelectedProfile(''); }}
                  className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
                >
                  <option value="">Select camera...</option>
                  {cameraList.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
                </select>
              </div>
              <div>
                <label htmlFor="hotkey-profile" className="block text-xs text-slate-400 mb-1">Profile to Activate</label>
                <select
                  id="hotkey-profile"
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
            </div>
            <div className="flex gap-3 mt-4">
              <button
                type="button"
                onClick={handleCreate}
                disabled={!name.trim() || !keyCombo || !selectedCamera || !selectedProfile}
                className="px-4 py-2 bg-horizon-500 text-slate-950 rounded-lg hover:bg-horizon-400 text-sm font-semibold disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-amber-400"
              >
                Create Hotkey
              </button>
              <button
                onClick={() => setShowForm(false)}
                className="px-4 py-2 bg-slate-700 text-slate-300 rounded-lg hover:bg-slate-600 text-sm"
              >
                Cancel
              </button>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Hotkey List */}
      {hotkeyList.length === 0 ? (
        <Card variant="glass">
          <CardContent>
            <div className="text-center py-12">
              <Keyboard className="w-10 h-10 text-slate-600 mx-auto mb-3" />
              <p className="text-slate-400 font-medium">No hotkeys configured</p>
              <p className="text-slate-500 text-sm mt-1">Add a hotkey to switch profiles with a keyboard shortcut</p>
            </div>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-3">
          {hotkeyList.map(hotkey => (
            <Card key={hotkey.id} variant="glass">
              <CardContent>
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-4">
                    <div className="p-2 rounded-lg bg-slate-700/50">
                      <Keyboard className="w-5 h-5 text-horizon-400" />
                    </div>
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-medium text-slate-200">{hotkey.name}</span>
                        <Badge variant={hotkey.is_enabled ? 'live' : 'offline'}>
                          {hotkey.is_enabled ? 'Active' : 'Disabled'}
                        </Badge>
                      </div>
                      <div className="flex items-center gap-3 mt-1 text-xs text-slate-500">
                        <kbd className="bg-slate-800 border border-slate-600 rounded px-2 py-0.5 font-mono text-slate-300">
                          {hotkey.key_combo}
                        </kbd>
                        <span>{getCameraName(hotkey.camera_id)}</span>
                        <span>{getProfileName(hotkey.profile_id)}</span>
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => handleToggle(hotkey)}
                      className="p-2 rounded-lg hover:bg-slate-700/50 transition-colors text-slate-400 hover:text-slate-200"
                      title={hotkey.is_enabled ? 'Disable' : 'Enable'}
                      aria-label={`${hotkey.is_enabled ? 'Disable' : 'Enable'} hotkey ${hotkey.name}`}
                    >
                      {hotkey.is_enabled
                        ? <ToggleRight className="w-5 h-5 text-emerald-400" aria-hidden="true" />
                        : <ToggleLeft className="w-5 h-5" aria-hidden="true" />
                      }
                    </button>
                    <button
                      type="button"
                      aria-label={`Delete hotkey ${hotkey.name}`}
                      onClick={() => handleDelete(hotkey.id)}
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

      {/* Usage hint */}
      <Card variant="glass">
        <CardContent>
          <div className="flex items-start gap-3">
            <Keyboard className="w-5 h-5 text-slate-500 mt-0.5 flex-shrink-0" />
            <div className="text-xs text-slate-500">
              <p className="font-medium text-slate-400 mb-1">How it works</p>
              <p>Hotkeys work anywhere in the dashboard. Press the key combo and the camera instantly switches to the bound profile. Great for quickly locking down areas when leaving — set a restricted zone profile and trigger it with a single keystroke.</p>
            </div>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
