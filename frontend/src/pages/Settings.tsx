import { useCallback, useEffect, useState, type FormEvent } from 'react';
import {
  Camera, Plus, Bell, Info, Mail, MessageSquare, Send, Phone,
  Cpu, HardDrive, Sliders, Shield, CheckCircle,
  Loader2, ChevronDown, ChevronUp, ExternalLink, Lock,
  Key, BellRing, X, Check, Settings2, Trash2, Search, Usb, Download, Sparkles,
  Users, UserPlus, UserX,
} from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { cn } from '@/lib/utils';
import {
  checkPasswordPolicy,
  passwordPolicyIsValid,
  PASSWORD_RULE_LABELS,
} from '@/lib/passwordPolicy';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Badge, StatusDot } from '@/components/ui/Badge';
import { useToast, useOptionalToast } from '@/components/ToastContext';
import { PendingFootageChanges } from '@/components/PendingFootageChanges';
import {
  auth, cameras as camerasApi, settings, systemApi, users as usersApi,
  type AuthenticatedUser, type Camera as CameraType, type ManagedUser,
  type NotificationPrefs, type SystemConfig, type AccountInfo,
  type NotificationTypePrefs, type DetectedDevice, type SystemInfo,
  type CameraCommissioning, type ModelRecommendationResponse,
} from '@/lib/api';

type SettingsTab = 'cameras' | 'notifications' | 'preferences' | 'system' | 'password' | 'account';
type DirtyChangeHandler = (dirty: boolean) => void;
const EMPTY_CAMERA_FORM = { name: '', source_type: 'usb', source_uri: '' };

export default function Settings() {
  const [activeTab, setActiveTab] = useState<SettingsTab>('cameras');
  const [hasUnsavedChanges, setHasUnsavedChanges] = useState(false);
  const [resetVersion, setResetVersion] = useState(0);
  const { addToast } = useToast();

  const tabs: { key: SettingsTab; label: string; icon: typeof Camera }[] = [
    { key: 'cameras', label: 'Cameras', icon: Camera },
    { key: 'notifications', label: 'Channels', icon: Bell },
    { key: 'preferences', label: 'Alerts', icon: BellRing },
    { key: 'system', label: 'System', icon: Sliders },
    { key: 'password', label: 'Security', icon: Key },
    { key: 'account', label: 'Account', icon: Shield },
  ];
  const activeLabel = tabs.find((tab) => tab.key === activeTab)?.label ?? 'Settings';
  const blockedMessage = `Save or discard changes in ${activeLabel} before switching sections.`;

  const reportBlockedNavigation = useCallback(() => {
    addToast(blockedMessage, 'warning');
  }, [addToast, blockedMessage]);

  useEffect(() => {
    if (!hasUnsavedChanges) return;
    const warnBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', warnBeforeUnload);
    return () => window.removeEventListener('beforeunload', warnBeforeUnload);
  }, [hasUnsavedChanges]);

  useEffect(() => {
    if (!hasUnsavedChanges) return;
    const blockDashboardLink = (event: MouseEvent) => {
      if (!(event.target instanceof Element)) return;
      const anchor = event.target.closest<HTMLAnchorElement>('a[href]');
      if (!anchor || anchor.target === '_blank' || anchor.hasAttribute('download')) return;
      const destination = new URL(anchor.href, window.location.href);
      if (
        destination.origin !== window.location.origin
        || destination.pathname.startsWith('/api/')
        || destination.pathname === '/settings'
      ) {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      reportBlockedNavigation();
    };
    document.addEventListener('click', blockDashboardLink, true);
    return () => document.removeEventListener('click', blockDashboardLink, true);
  }, [hasUnsavedChanges, reportBlockedNavigation]);

  const selectTab = (nextTab: SettingsTab) => {
    if (nextTab === activeTab) return;
    if (hasUnsavedChanges) {
      reportBlockedNavigation();
      return;
    }
    setHasUnsavedChanges(false);
    setActiveTab(nextTab);
  };

  const discardChanges = () => {
    setHasUnsavedChanges(false);
    setResetVersion((version) => version + 1);
    addToast(`${activeLabel} changes discarded`, 'info');
  };

  return (
    <div className="space-y-6 animate-fade-in max-w-5xl">
      <div>
        <h1 className="text-2xl font-display font-bold text-white">Settings</h1>
        <p className="text-sm text-slate-400 mt-1">Configure your Sentinel system</p>
      </div>

      {/* Tab Navigation */}
      <div
        role="tablist"
        aria-label="Settings sections"
        className="flex gap-1 p-1 rounded-xl"
        style={{ background: 'rgba(15, 22, 35, 0.6)', border: '1px solid rgba(42, 53, 72, 0.4)' }}
      >
        {tabs.map((tab) => (
          <button
            key={tab.key}
            id={`settings-tab-${tab.key}`}
            type="button"
            role="tab"
            aria-selected={activeTab === tab.key}
            aria-controls={`settings-panel-${tab.key}`}
            aria-label={tab.label}
            onClick={() => selectTab(tab.key)}
            aria-disabled={hasUnsavedChanges && activeTab !== tab.key}
            className={cn(
              'flex items-center gap-2 px-4 py-2.5 rounded-lg text-sm font-medium transition-all duration-200 flex-1 justify-center',
              activeTab === tab.key
                ? 'text-horizon-400'
                : 'text-slate-400 hover:text-slate-200'
            )}
            style={activeTab === tab.key ? {
              background: 'rgba(245, 158, 11, 0.08)',
              boxShadow: 'inset 0 0 0 1px rgba(245, 158, 11, 0.12)',
            } : {}}
          >
            <tab.icon className="w-4 h-4" aria-hidden="true" />
            <span className="hidden sm:inline">{tab.label}</span>
            {hasUnsavedChanges && activeTab !== tab.key && (
              <Lock className="w-3 h-3 text-slate-400" aria-hidden="true" />
            )}
          </button>
        ))}
      </div>

      {hasUnsavedChanges && (
        <div
          role="status"
          className="rounded-xl px-4 py-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3"
          style={{ background: 'rgba(245, 158, 11, 0.07)', border: '1px solid rgba(245, 158, 11, 0.2)' }}
        >
          <div className="flex items-start gap-3">
            <Lock className="w-4 h-4 text-horizon-400 mt-0.5 flex-shrink-0" />
            <div>
              <p className="text-sm font-medium text-horizon-200">Unsaved {activeLabel} changes</p>
              <p className="text-xs text-slate-400 mt-0.5">
                Save this subsection before opening another dashboard section.
              </p>
            </div>
          </div>
          <button type="button" onClick={discardChanges} className="btn-ghost text-xs whitespace-nowrap">
            Discard changes
          </button>
        </div>
      )}

      {/* Tab Content */}
      <div
        id={`settings-panel-${activeTab}`}
        role="tabpanel"
        aria-labelledby={`settings-tab-${activeTab}`}
        className="animate-fade-in"
        key={`${activeTab}-${resetVersion}`}
      >
        {activeTab === 'cameras' && <CamerasTab onDirtyChange={setHasUnsavedChanges} />}
        {activeTab === 'notifications' && <NotificationsTab onDirtyChange={setHasUnsavedChanges} />}
        {activeTab === 'preferences' && <NotificationPreferencesTab onDirtyChange={setHasUnsavedChanges} />}
        {activeTab === 'system' && <SystemTab onDirtyChange={setHasUnsavedChanges} />}
        {activeTab === 'password' && <PasswordTab onDirtyChange={setHasUnsavedChanges} />}
        {activeTab === 'account' && <AccountTab />}
      </div>
    </div>
  );
}

// ============================================================================
// CAMERAS TAB
// ============================================================================
function CamerasTab({ onDirtyChange }: { onDirtyChange: DirtyChangeHandler }) {
  const navigate = useNavigate();
  const { addToast } = useToast();
  const [cameraList, setCameraList] = useState<CameraType[]>([]);
  const [showScanner, setShowScanner] = useState(false);
  const [showAddCamera, setShowAddCamera] = useState(false);
  const [newCamera, setNewCamera] = useState(EMPTY_CAMERA_FORM);
  const [setupPromptCameraId, setSetupPromptCameraId] = useState<number | null>(null);
  const [addError, setAddError] = useState<string | null>(null);
  const [addLoading, setAddLoading] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [detectedDevices, setDetectedDevices] = useState<DetectedDevice[]>([]);
  const [detectLoading, setDetectLoading] = useState(false);
  const [detectError, setDetectError] = useState<string | null>(null);
  const [addingDevicePath, setAddingDevicePath] = useState<string | null>(null);
  const [listLoading, setListLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);
  const manualFormDirty = (
    showAddCamera
    && (
      newCamera.name !== EMPTY_CAMERA_FORM.name
      || newCamera.source_type !== EMPTY_CAMERA_FORM.source_type
      || newCamera.source_uri !== EMPTY_CAMERA_FORM.source_uri
    )
  );

  useEffect(() => {
    onDirtyChange(manualFormDirty);
  }, [manualFormDirty, onDirtyChange]);

  const fetchCameras = () => {
    setListLoading(true);
    setListError(null);
    camerasApi.list().then(({ data }) => {
      setCameraList(data);
      setListLoading(false);
    }).catch((err) => {
      const msg = err.response?.data?.detail || err.message || 'Failed to load cameras';
      setListError(msg);
      setListLoading(false);
    });
  };

  const fetchDevices = async () => {
    setDetectLoading(true);
    setDetectError(null);
    try {
      const { data } = await camerasApi.detect();
      setDetectedDevices(data);
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      const msg = e.response?.data?.detail || e.message || 'Failed to detect devices';
      setDetectError(msg);
    } finally {
      setDetectLoading(false);
    }
  };

  const startScan = () => {
    if (manualFormDirty) {
      addToast('Save or cancel the manual camera before starting a scan', 'warning');
      return;
    }
    setShowScanner(true);
    setShowAddCamera(false);
    setAddError(null);
    void fetchDevices();
  };

  const detectedCameraName = (device: DetectedDevice) => (
    device.name.replace(/[^a-zA-Z0-9 _.-]/g, '').trim()
    || `Camera ${device.path.replace('/dev/video', '')}`
  );

  const handleAddDetectedCamera = async (device: DetectedDevice) => {
    const name = detectedCameraName(device);
    setAddingDevicePath(device.path);
    setAddError(null);
    try {
      const { data: created } = await camerasApi.create({
        name,
        source_type: device.source_type,
        source_uri: device.path,
        resolution: device.resolution,
        fps: device.fps,
      });
      setDetectedDevices((current) => current.map((item) => (
        item.path === device.path ? { ...item, in_use: true } : item
      )));
      addToast(`Camera "${name}" added successfully`, 'success');
      fetchCameras();
      setSetupPromptCameraId(created.id);
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      const msg = e.response?.data?.detail || e.message || 'Failed to add camera';
      setAddError(msg);
      addToast(msg, 'error');
    } finally {
      setAddingDevicePath(null);
    }
  };

  useEffect(() => {
    // Initial remote data hydration belongs to this route lifecycle.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    fetchCameras();
  }, []);

  const handleDeleteCamera = async (camId: number, camName: string) => {
    if (!confirm(`Delete camera "${camName}"? This will also delete all its profiles, zones, and associated data. This cannot be undone.`)) return;
    setDeleteError(null);
    try {
      const response = await camerasApi.delete(camId);
      if (response.status !== 202) {
        addToast(`Camera "${camName}" deleted`, 'success');
      }
      fetchCameras();
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      const msg = e.response?.data?.detail || e.message || 'Failed to delete camera';
      setDeleteError(msg);
      addToast(msg, 'error');
    }
  };

  const handleAddCamera = async (e: FormEvent) => {
    e.preventDefault();
    setAddError(null);
    setAddLoading(true);
    try {
      const { data: created } = await camerasApi.create(newCamera);
      addToast(`Camera "${newCamera.name}" added successfully`, 'success');
      setNewCamera(EMPTY_CAMERA_FORM);
      setShowAddCamera(false);
      fetchCameras();
      setSetupPromptCameraId(created.id);
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string | { msg: string }[] } }; message?: string };
      let msg = 'Failed to add camera';
      if (e.response?.data?.detail) {
        if (typeof e.response.data.detail === 'string') {
          msg = e.response.data.detail;
        } else if (Array.isArray(e.response.data.detail)) {
          msg = e.response.data.detail.map((d) => d.msg).join('. ');
        }
      } else if (e.message) {
        msg = e.message;
      }
      setAddError(msg);
      addToast(msg, 'error');
    } finally {
      setAddLoading(false);
    }
  };

  return (
    <div className="space-y-4">
      {/* Global errors */}
      {deleteError && (
        <div className="rounded-lg px-4 py-3 text-sm text-red-400 animate-slide-in-up flex items-center justify-between"
             style={{ background: 'rgba(239, 68, 68, 0.08)', border: '1px solid rgba(239, 68, 68, 0.15)' }}>
          <span>{deleteError}</span>
          <button type="button" aria-label="Dismiss error" onClick={() => setDeleteError(null)} className="text-red-400 hover:text-red-300 ml-2"><X className="w-4 h-4" aria-hidden="true" /></button>
        </div>
      )}

      <Card variant="glass">
        <CardHeader className="flex flex-row items-center justify-between">
          <CardTitle className="flex items-center gap-2">
            <Camera className="w-4 h-4 text-horizon-500" /> Camera Management
          </CardTitle>
          <div className="flex items-center gap-2">
            <button
              onClick={startScan}
              disabled={detectLoading}
              className="btn-primary text-xs flex items-center gap-1.5 py-2"
            >
              {detectLoading
                ? <Loader2 className="w-3.5 h-3.5 animate-spin" />
                : <Search className="w-3.5 h-3.5" />}
              {detectLoading ? 'Scanning...' : 'Scan for cameras'}
            </button>
            <button
              onClick={() => {
                if (manualFormDirty) {
                  addToast('Save or cancel the manual camera before closing it', 'warning');
                  return;
                }
                setShowAddCamera(!showAddCamera);
                setShowScanner(false);
                setAddError(null);
              }}
              className="btn-ghost text-xs flex items-center gap-1.5 py-2"
            >
              <Plus className="w-3.5 h-3.5" /> Add manually
            </button>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          {showScanner && (
            <div className="rounded-lg p-4 space-y-4 animate-slide-in-up"
                 style={{ background: 'rgba(12, 17, 29, 0.5)', border: '1px solid rgba(42, 53, 72, 0.5)' }}>
              <div className="flex items-start justify-between gap-4">
                <div>
                  <h3 className="text-sm font-semibold text-slate-100 flex items-center gap-2">
                    <Search className="w-4 h-4 text-horizon-500" />
                    Camera scan
                  </h3>
                  <p className="text-xs text-slate-500 mt-1">
                    Choose a camera and Sentinel will configure its connection automatically.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setShowScanner(false)}
                  className="text-slate-500 hover:text-slate-300 transition-colors"
                  aria-label="Close camera scan"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>

              {detectLoading ? (
                <div className="text-center py-8">
                  <Loader2 className="w-8 h-8 text-horizon-500 mx-auto mb-3 animate-spin" />
                  <p className="text-sm text-slate-300">Looking for laptop and USB cameras...</p>
                  <p className="text-xs text-slate-500 mt-1">This usually takes a few seconds.</p>
                </div>
              ) : detectError ? (
                <div className="rounded-lg px-4 py-4 text-center"
                     style={{ background: 'rgba(245, 158, 11, 0.05)', border: '1px solid rgba(245, 158, 11, 0.14)' }}>
                  <p className="text-sm text-amber-400">Camera scan could not finish</p>
                  <p className="text-xs text-slate-500 mt-1">{detectError}</p>
                  <button type="button" onClick={() => void fetchDevices()} className="btn-ghost text-xs mt-3">
                    Try again
                  </button>
                </div>
              ) : detectedDevices.length === 0 ? (
                <div className="rounded-lg px-4 py-7 text-center"
                     style={{ background: 'rgba(15, 22, 35, 0.35)', border: '1px dashed rgba(71, 85, 105, 0.35)' }}>
                  <Camera className="w-9 h-9 text-slate-600 mx-auto mb-3" />
                  <p className="text-sm font-medium text-slate-300">No available cameras found</p>
                  <p className="text-xs text-slate-500 mt-1 max-w-md mx-auto">
                    Connect a USB camera or enable your laptop camera, then scan again.
                  </p>
                  <button type="button" onClick={() => void fetchDevices()} className="btn-primary text-xs mt-4">
                    Scan again
                  </button>
                </div>
              ) : (
                <div className="space-y-2">
                  <p className="text-xs text-emerald-400 flex items-center gap-1.5">
                    <CheckCircle className="w-3.5 h-3.5" />
                    Found {detectedDevices.length} {detectedDevices.length === 1 ? 'camera' : 'cameras'}
                  </p>
                  {detectedDevices.map((device) => (
                    <div
                      key={device.path}
                      className="rounded-lg p-3 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
                      style={{
                        background: 'rgba(12, 17, 29, 0.45)',
                        border: '1px solid rgba(42, 53, 72, 0.45)',
                      }}
                    >
                      <div className="flex items-center gap-3 min-w-0">
                        <div className="w-9 h-9 rounded-lg flex items-center justify-center flex-shrink-0"
                             style={{ background: 'rgba(59, 130, 246, 0.1)' }}>
                          <Usb className="w-4 h-4 text-blue-400" />
                        </div>
                        <div className="min-w-0">
                          <p className="text-sm font-medium text-slate-200 truncate">{device.name}</p>
                          <p className="text-xs text-slate-500">
                            {device.source_type.toUpperCase()} · {device.resolution} @ {device.fps} FPS · Source {device.path}
                          </p>
                        </div>
                      </div>
                      {device.in_use ? (
                        <Badge variant="success" className="self-start sm:self-auto">Already added</Badge>
                      ) : (
                        <button
                          type="button"
                          onClick={() => void handleAddDetectedCamera(device)}
                          disabled={addingDevicePath !== null}
                          className="btn-primary text-xs py-2 flex items-center justify-center gap-1.5 flex-shrink-0"
                          aria-label={`Add ${device.name}`}
                        >
                          {addingDevicePath === device.path
                            ? <Loader2 className="w-3.5 h-3.5 animate-spin" />
                            : <Plus className="w-3.5 h-3.5" />}
                          {addingDevicePath === device.path ? 'Adding...' : 'Add camera'}
                        </button>
                      )}
                    </div>
                  ))}
                  <button
                    type="button"
                    onClick={() => void fetchDevices()}
                    className="text-xs text-slate-400 hover:text-slate-200 flex items-center gap-1.5 pt-1 transition-colors"
                  >
                    <Search className="w-3.5 h-3.5" /> Scan again
                  </button>
                </div>
              )}

              {addError && (
                <div className="rounded-lg px-4 py-3 text-sm text-red-400"
                     style={{ background: 'rgba(239, 68, 68, 0.08)', border: '1px solid rgba(239, 68, 68, 0.15)' }}>
                  {addError}
                </div>
              )}
            </div>
          )}

          {showAddCamera && (
            <div className="rounded-lg p-4 space-y-4 animate-slide-in-up"
                 style={{ background: 'rgba(12, 17, 29, 0.5)', border: '1px solid rgba(42, 53, 72, 0.5)' }}>

              <div>
                <h3 className="text-sm font-semibold text-slate-100">Add camera manually</h3>
                <p className="text-xs text-slate-500 mt-1">
                  Use this for RTSP, CSI, or a known device path.
                </p>
              </div>

              {/* Manual entry form */}
              <form onSubmit={handleAddCamera} className="space-y-3">
                <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                  <div>
                    <label htmlFor="manual-cam-name" className="section-label mb-1.5 block">Name</label>
                    <input id="manual-cam-name" type="text" value={newCamera.name}
                      onChange={(e) => setNewCamera({ ...newCamera, name: e.target.value })}
                      placeholder="Front Door" className="input-field" required />
                  </div>
                  <div>
                    <label htmlFor="manual-cam-type" className="section-label mb-1.5 block">Type</label>
                    <select id="manual-cam-type" value={newCamera.source_type}
                      onChange={(e) => setNewCamera({ ...newCamera, source_type: e.target.value })}
                      className="input-field">
                      <option value="usb">USB</option>
                      <option value="csi">CSI</option>
                      <option value="rtsp">RTSP</option>
                    </select>
                  </div>
                  <div>
                    <label htmlFor="manual-cam-uri" className="section-label mb-1.5 block">Source URI</label>
                    <input id="manual-cam-uri" type="text" value={newCamera.source_uri}
                      onChange={(e) => setNewCamera({ ...newCamera, source_uri: e.target.value })}
                      placeholder={newCamera.source_type === 'rtsp' ? 'rtsp://192.168.1.100:554/stream' : '0 or /dev/video0'}
                      className="input-field" required />
                    {newCamera.source_type === 'rtsp' && (
                      <p className="text-xs text-slate-500 mt-1">Format: rtsp://IP:PORT/path</p>
                    )}
                  </div>
                </div>

                {/* Error display */}
                {addError && (
                  <div className="rounded-lg px-4 py-3 text-sm text-red-400 animate-slide-in-up"
                       style={{ background: 'rgba(239, 68, 68, 0.08)', border: '1px solid rgba(239, 68, 68, 0.15)' }}>
                    {addError}
                  </div>
                )}

                <div className="flex gap-2 justify-end">
                  <button
                    type="button"
                    onClick={() => {
                      setNewCamera(EMPTY_CAMERA_FORM);
                      setShowAddCamera(false);
                      setAddError(null);
                    }}
                    className="btn-ghost text-xs"
                  >
                    Cancel
                  </button>
                  <button type="submit" disabled={addLoading} className="btn-primary text-xs py-2 flex items-center gap-1.5">
                    {addLoading && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                    {addLoading ? 'Adding...' : 'Save Camera'}
                  </button>
                </div>
              </form>
            </div>
          )}

          {/* Camera list */}
          {listLoading ? (
            <div className="text-center py-10">
              <Loader2 className="w-8 h-8 text-slate-600 mx-auto mb-3 animate-spin" />
              <p className="text-slate-500 text-sm">Loading cameras...</p>
            </div>
          ) : listError ? (
            <div className="text-center py-10">
              <Camera className="w-10 h-10 text-red-500/50 mx-auto mb-3" />
              <p className="text-red-400 font-medium text-sm">{listError}</p>
              <button onClick={fetchCameras} className="btn-ghost text-xs mt-3">Retry</button>
            </div>
          ) : cameraList.length === 0 ? (
            <div className="text-center py-10">
              <Camera className="w-10 h-10 text-slate-700 mx-auto mb-3" />
              <p className="text-slate-400 font-medium">No cameras configured</p>
              <p className="text-slate-500 text-xs mt-1">Scan for a laptop or USB camera to get started</p>
              <button onClick={startScan} className="btn-primary text-xs mt-4 flex items-center gap-1.5 mx-auto">
                <Search className="w-3.5 h-3.5" /> Scan for cameras
              </button>
            </div>
          ) : (
            <div className="space-y-2">
              {cameraList.map((cam) => (
                <div key={cam.id} className="rounded-lg p-4 flex items-center justify-between transition-colors"
                     style={{ background: 'rgba(12, 17, 29, 0.3)', border: '1px solid rgba(42, 53, 72, 0.3)' }}>
                  <div className="flex items-center gap-3 min-w-0">
                    <StatusDot status={cam.is_online ? 'online' : 'offline'} />
                    <div className="min-w-0">
                      <span className="text-sm font-medium text-slate-200 block">{cam.name}</span>
                      <span className="text-xs text-slate-500">
                        {cam.source_type.toUpperCase()} | {cam.source_uri} | {cam.resolution} @ {cam.fps}fps
                      </span>
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      onClick={() => {
                        if (manualFormDirty) {
                          addToast('Save or cancel the manual camera before opening profiles', 'warning');
                          return;
                        }
                        navigate(`/cameras/${cam.id}/profiles`);
                      }}
                      className="btn-ghost text-xs flex items-center gap-1.5 py-1.5 px-2.5"
                    >
                      <Settings2 className="w-3.5 h-3.5" /> Manage Profiles
                    </button>
                    <button
                      onClick={() => handleDeleteCamera(cam.id, cam.name)}
                      className="btn-ghost text-xs flex items-center gap-1.5 py-1.5 px-2.5 text-red-400 hover:text-red-300 hover:bg-red-500/10"
                    >
                      <Trash2 className="w-3.5 h-3.5" /> Delete
                    </button>
                    <Badge variant={cam.is_enabled ? 'success' : 'info'}>
                      {cam.is_enabled ? 'Enabled' : 'Disabled'}
                    </Badge>
                  </div>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Setup prompt modal */}
      {setupPromptCameraId !== null && (
        <CommissioningModal
          cameraId={setupPromptCameraId}
          onClose={() => setSetupPromptCameraId(null)}
          onSetup={() => navigate(`/cameras/${setupPromptCameraId}/setup`)}
        />
      )}
    </div>
  );
}

function CommissioningModal({
  cameraId,
  onClose,
  onSetup,
}: {
  cameraId: number;
  onClose: () => void;
  onSetup: () => void;
}) {
  const [result, setResult] = useState<CameraCommissioning | null>(null);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [onClose]);

  useEffect(() => {
    let active = true;
    const refresh = () => {
      camerasApi.commissioning(cameraId)
        .then(({ data }) => {
          if (active) setResult(data);
        })
        .catch(() => {
          if (active) setResult(null);
        });
    };
    refresh();
    const timer = window.setInterval(refresh, 2000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [cameraId]);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center" onClick={onClose}>
      <div className="absolute inset-0 bg-black/60 backdrop-blur-sm" aria-hidden="true" />
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="commissioning-modal-title"
        className="relative rounded-xl p-6 max-w-md w-full mx-4 animate-slide-in-up"
        style={{ background: 'rgba(15, 22, 35, 0.95)', border: '1px solid rgba(42, 53, 72, 0.6)' }}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="text-center mb-4">
          {result?.status === 'ready'
            ? <CheckCircle className="w-10 h-10 text-emerald-400 mx-auto mb-3" />
            : <Loader2 className="w-10 h-10 text-horizon-400 mx-auto mb-3 animate-spin" />}
          <h3 id="commissioning-modal-title" className="text-lg font-display font-bold text-white">
            {result?.status === 'ready' ? 'Camera Ready' : 'Commissioning Camera'}
          </h3>
          <p className="text-sm text-slate-400 mt-1">
            Sentinel is checking the connection and first live frame.
          </p>
        </div>
        <div className="space-y-2 mb-5">
          {(result?.checks ?? []).map((check) => (
            <div key={check.key} className="rounded-lg border border-slate-700/60 bg-slate-900/40 p-3">
              <div className="flex items-start gap-2">
                {check.passed
                  ? <Check className="w-4 h-4 text-emerald-400 mt-0.5" />
                  : <Loader2 className="w-4 h-4 text-amber-400 mt-0.5 animate-spin" />}
                <div>
                  <p className="text-xs text-slate-300">{check.detail}</p>
                  {check.action && <p className="text-xs text-amber-400 mt-1">{check.action}</p>}
                </div>
              </div>
            </div>
          ))}
        </div>
        <div className="flex gap-3 justify-center">
          <button onClick={onClose} className="btn-ghost text-sm px-4 py-2">Later</button>
          <button
            onClick={onSetup}
            disabled={result?.status !== 'ready'}
            className="btn-primary text-sm px-4 py-2 disabled:opacity-50"
          >
            Set Up Zones
          </button>
        </div>
      </div>
    </div>
  );
}

// ============================================================================
// NOTIFICATIONS TAB
// ============================================================================
function NotificationsTab({ onDirtyChange }: { onDirtyChange: DirtyChangeHandler }) {
  const { addToast } = useToast();
  const [prefs, setPrefs] = useState<NotificationPrefs>({});
  const [savedPrefs, setSavedPrefs] = useState<NotificationPrefs | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState<string | null>(null);
  const [testResult, setTestResult] = useState<{ channel: string; success: boolean } | null>(null);
  const [expandedChannel, setExpandedChannel] = useState<string | null>(null);

  useEffect(() => {
    settings.getNotifications().then(({ data }) => {
      setPrefs(data);
      setSavedPrefs(data);
      setLoading(false);
    }).catch(() => setLoading(false));
  }, []);

  const isDirty = savedPrefs !== null && JSON.stringify(prefs) !== JSON.stringify(savedPrefs);
  useEffect(() => {
    onDirtyChange(isDirty);
  }, [isDirty, onDirtyChange]);

  const handleSave = async () => {
    setSaving(true);
    try {
      await settings.updateNotifications(prefs);
      const { data } = await settings.getNotifications();
      setPrefs(data);
      setSavedPrefs(data);
      addToast('Notification settings saved', 'success');
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      addToast(e.response?.data?.detail || e.message || 'Failed to save notification settings', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async (channel: string) => {
    setTesting(channel);
    setTestResult(null);
    try {
      await settings.testChannel(channel);
      setTestResult({ channel, success: true });
      addToast(`Test ${channel} notification sent`, 'success');
    } catch {
      setTestResult({ channel, success: false });
      addToast(`Test ${channel} notification failed`, 'error');
    } finally {
      setTesting(null);
    }
  };

  const updateChannel = (channel: string, field: string, value: string | number | boolean) => {
    setPrefs((prev) => ({
      ...prev,
      [channel]: { ...(prev as Record<string, Record<string, unknown>>)[channel], [field]: value },
    }));
  };

  if (loading) {
    return <div className="glass-card p-8 text-center text-slate-500">Loading notification settings...</div>;
  }

  const channels = [
    {
      key: 'email',
      label: 'Email (SMTP)',
      icon: Mail,
      desc: 'Send alert emails with embedded thumbnails via SMTP',
      fields: [
        { key: 'to_email', label: 'Recipient Email', type: 'email', placeholder: 'alerts@yourbusiness.com' },
        { key: 'smtp_host', label: 'SMTP Host', type: 'text', placeholder: 'smtp.gmail.com' },
        { key: 'smtp_port', label: 'SMTP Port', type: 'number', placeholder: '587' },
        { key: 'smtp_user', label: 'SMTP Username', type: 'text', placeholder: 'alerts@yourbusiness.com' },
        { key: 'smtp_password', label: 'SMTP Password', type: 'password', placeholder: 'App password' },
      ],
    },
    {
      key: 'telegram',
      label: 'Telegram',
      icon: Send,
      desc: 'Instant alerts with photos and video clips via Telegram Bot',
      fields: [
        { key: 'bot_token', label: 'Bot Token', type: 'password', placeholder: '123456789:ABCDEfghijklmnop...' },
        { key: 'chat_id', label: 'Chat ID', type: 'text', placeholder: '-1001234567890' },
      ],
    },
    {
      key: 'sms',
      label: 'SMS (Twilio)',
      icon: Phone,
      desc: 'Critical alert SMS via Twilio (rate-limited: 1 per 5 min per alert type)',
      fields: [
        { key: 'to_number', label: 'Phone Number', type: 'tel', placeholder: '+1234567890' },
        { key: 'account_sid', label: 'Account SID', type: 'password', placeholder: 'ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx' },
        { key: 'auth_token', label: 'Auth Token', type: 'password', placeholder: 'Your Twilio auth token' },
        { key: 'from_number', label: 'From Number', type: 'tel', placeholder: '+1098765432' },
      ],
    },
    {
      key: 'whatsapp',
      label: 'WhatsApp',
      icon: MessageSquare,
      desc: 'Alert messages via WhatsApp Business API (Twilio)',
      fields: [
        { key: 'to_number', label: 'WhatsApp Number', type: 'tel', placeholder: '+1234567890' },
        { key: 'account_sid', label: 'Account SID', type: 'password', placeholder: 'ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx' },
        { key: 'auth_token', label: 'Auth Token', type: 'password', placeholder: 'Your Twilio auth token' },
        { key: 'from_number', label: 'From Number', type: 'tel', placeholder: '+1098765432' },
      ],
    },
  ];

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-sm text-slate-400">Configure where and how you receive alert notifications</p>
        <button onClick={handleSave} disabled={saving || !isDirty} className="btn-primary text-xs py-2 flex items-center gap-1.5">
          {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <CheckCircle className="w-3.5 h-3.5" />}
          Save All Changes
        </button>
      </div>

      {channels.map((channel) => {
        const channelPrefs = (prefs as Record<string, Record<string, unknown>>)[channel.key] || {};
        const isEnabled = channelPrefs.enabled === true;
        const isExpanded = expandedChannel === channel.key;

        return (
          <Card key={channel.key} variant="glass" className={cn(isEnabled && 'glow-amber')}>
            <button
              type="button"
              aria-expanded={isExpanded}
              className="w-full text-left px-5 py-4 flex items-center justify-between cursor-pointer"
              onClick={() => setExpandedChannel(isExpanded ? null : channel.key)}
            >
              <div className="flex items-center gap-3">
                <div className="p-2 rounded-lg" style={{ background: isEnabled ? 'rgba(245, 158, 11, 0.08)' : 'rgba(42, 53, 72, 0.5)' }}>
                  <channel.icon className={cn('w-4 h-4', isEnabled ? 'text-horizon-400' : 'text-slate-500')} aria-hidden="true" />
                </div>
                <div>
                  <p className="text-sm font-medium text-slate-200">{channel.label}</p>
                  <p className="text-xs text-slate-400">{channel.desc}</p>
                </div>
              </div>
              <div className="flex items-center gap-3">
                <Badge variant={isEnabled ? 'success' : 'info'}>
                  {isEnabled ? 'Active' : 'Inactive'}
                </Badge>
                {isExpanded ? <ChevronUp className="w-4 h-4 text-slate-400" aria-hidden="true" /> : <ChevronDown className="w-4 h-4 text-slate-400" aria-hidden="true" />}
              </div>
            </button>

            {isExpanded && (
              <CardContent className="pt-0 animate-slide-in-up">
                <div style={{ borderTop: '1px solid rgba(42, 53, 72, 0.4)' }} className="pt-4 space-y-4">
                  {/* Enable toggle */}
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-medium text-slate-300">Enable {channel.label}</span>
                    <ToggleSwitch
                      enabled={isEnabled}
                      label={`Enable ${channel.label}`}
                      onToggle={() => updateChannel(channel.key, 'enabled', !isEnabled)}
                    />
                  </div>

                  {/* Channel-specific fields */}
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    {channel.fields.map((field) => {
                      const fieldId = `notify-${channel.key}-${field.key}`;
                      return (
                        <div key={field.key}>
                          <label htmlFor={fieldId} className="section-label mb-1.5 block">{field.label}</label>
                          <input
                            id={fieldId}
                            type={field.type}
                            value={String(channelPrefs[field.key] ?? '')}
                            onChange={(e) => updateChannel(channel.key, field.key, field.type === 'number' ? Number(e.target.value) : e.target.value)}
                            placeholder={field.placeholder}
                            className="input-field"
                          />
                        </div>
                      );
                    })}
                    <div>
                      <label htmlFor={`notify-${channel.key}-hourly-budget`} className="section-label mb-1.5 block">Alert Budget / Hour</label>
                      <input
                        id={`notify-${channel.key}-hourly-budget`}
                        type="number"
                        min={1}
                        max={1000}
                        value={String(channelPrefs.hourly_budget ?? 60)}
                        onChange={(event) => updateChannel(
                          channel.key,
                          'hourly_budget',
                          Number(event.target.value),
                        )}
                        className="input-field"
                      />
                      <p className="text-xs text-slate-500 mt-1">
                        Limits notification fatigue; critical alerts always bypass this budget.
                      </p>
                    </div>
                  </div>

                  {/* Test button */}
                  <div className="flex items-center gap-3 pt-2">
                    <button
                      onClick={() => handleTest(channel.key)}
                      disabled={!isEnabled || testing === channel.key}
                      className="btn-secondary text-xs py-2 flex items-center gap-1.5"
                    >
                      {testing === channel.key ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : (
                        <Send className="w-3.5 h-3.5" />
                      )}
                      Send Test
                    </button>
                    {testResult?.channel === channel.key && (
                      <span className={cn('text-xs font-medium', testResult.success ? 'text-emerald-400' : 'text-red-400')}>
                        {testResult.success ? 'Test sent successfully!' : 'Test failed — check credentials'}
                      </span>
                    )}
                  </div>
                </div>
              </CardContent>
            )}
          </Card>
        );
      })}
    </div>
  );
}

// ============================================================================
// SYSTEM TAB
// ============================================================================
function SystemTab({ onDirtyChange }: { onDirtyChange: DirtyChangeHandler }) {
  const { addToast } = useToast();
  const [config, setConfig] = useState<SystemConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [localConfig, setLocalConfig] = useState<Partial<SystemConfig>>({});
  const [readiness, setReadiness] = useState<Awaited<ReturnType<typeof systemApi.readiness>>['data'] | null>(null);
  const [continuity, setContinuity] = useState<Awaited<ReturnType<typeof systemApi.continuity>>['data'] | null>(null);
  const [modelRecommendation, setModelRecommendation] = useState<ModelRecommendationResponse | null>(null);
  const [applyingRecommendation, setApplyingRecommendation] = useState(false);
  const [footageRefresh, setFootageRefresh] = useState(0);
  const isDirty = config !== null && (
    localConfig.confidence_threshold !== config.confidence_threshold
    || localConfig.retention_days !== config.retention_days
    || localConfig.model_name !== config.model_name
    || localConfig.precision !== config.precision
    || localConfig.input_size !== config.input_size
    || localConfig.resource_mode !== config.resource_mode
    || localConfig.timezone !== config.timezone
  );

  useEffect(() => {
    onDirtyChange(isDirty);
  }, [isDirty, onDirtyChange]);

  const refreshReadiness = useCallback(() => {
    systemApi.readiness().then(({ data }) => setReadiness(data)).catch(() => setReadiness(null));
    systemApi.continuity().then(({ data }) => setContinuity(data)).catch(() => setContinuity(null));
    systemApi.modelRecommendation()
      .then(({ data }) => setModelRecommendation(data))
      .catch(() => setModelRecommendation(null));
  }, []);

  const loadSystem = useCallback((resetState = true) => {
    if (resetState) {
      setLoading(true);
      setLoadError(null);
    }
    settings.getSystem().then(({ data }) => {
      setConfig(data);
      setLocalConfig({
        confidence_threshold: data.confidence_threshold,
        retention_days: data.retention_days,
        model_name: data.model_name,
        precision: data.precision,
        input_size: data.input_size,
        resource_mode: data.resource_mode,
        timezone: data.timezone,
      });
      setLoading(false);
    }).catch((err: unknown) => {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      setLoadError(e.response?.data?.detail || e.message || 'Could not load system configuration.');
      setLoading(false);
    });
  }, []);

  useEffect(() => {
    let active = true;
    settings.getSystem().then(({ data }) => {
      if (!active) return;
      setConfig(data);
      setLocalConfig({
        confidence_threshold: data.confidence_threshold,
        retention_days: data.retention_days,
        model_name: data.model_name,
        precision: data.precision,
        input_size: data.input_size,
        resource_mode: data.resource_mode,
        timezone: data.timezone,
      });
      setLoading(false);
    }).catch((err: unknown) => {
      if (!active) return;
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      setLoadError(e.response?.data?.detail || e.message || 'Could not load system configuration.');
      setLoading(false);
    });
    refreshReadiness();
    return () => {
      active = false;
    };
  }, [refreshReadiness]);

  const handleSave = async () => {
    if (!config) return;
    setSaving(true);
    let inferenceSaved = false;
    try {
      const tenantUpdate: Partial<SystemConfig> = {};
      if (localConfig.retention_days !== config.retention_days) {
        tenantUpdate.retention_days = localConfig.retention_days;
      }
      if (localConfig.timezone !== config.timezone) {
        tenantUpdate.timezone = localConfig.timezone;
      }

      const inferenceUpdate: Partial<SystemConfig> = {};
      if (config.can_manage_appliance) {
        if (localConfig.confidence_threshold !== config.confidence_threshold) {
          inferenceUpdate.confidence_threshold = localConfig.confidence_threshold;
        }
        if (localConfig.model_name !== config.model_name) {
          inferenceUpdate.model_name = localConfig.model_name;
        }
        if (localConfig.precision !== config.precision) {
          inferenceUpdate.precision = localConfig.precision;
        }
        if (localConfig.input_size !== config.input_size) {
          inferenceUpdate.input_size = localConfig.input_size;
        }
        if (localConfig.resource_mode !== config.resource_mode) {
          inferenceUpdate.resource_mode = localConfig.resource_mode;
        }
      }

      const inferenceChanged = Object.keys(inferenceUpdate).length > 0;
      const tenantChanged = Object.keys(tenantUpdate).length > 0;
      if (inferenceChanged) {
        await settings.updateSystem(inferenceUpdate);
        inferenceSaved = true;
      }
      let retentionPending = false;
      if (tenantChanged) {
        const { data: result } = await settings.updateSystem(tenantUpdate);
        retentionPending = Boolean((result as { pending_change?: unknown }).pending_change);
        if (retentionPending) setFootageRefresh((n) => n + 1);
      }
      const { data } = await settings.getSystem();
      setConfig(data);
      setLocalConfig({
        confidence_threshold: data.confidence_threshold,
        retention_days: data.retention_days,
        model_name: data.model_name,
        precision: data.precision,
        input_size: data.input_size,
        resource_mode: data.resource_mode,
        timezone: data.timezone,
      });
      addToast(
        retentionPending
          ? 'Shorter retention requested. It needs owner approval and takes effect 7 days after approval.'
          : inferenceChanged
          ? 'System settings saved; restart inference to apply AI changes'
          : tenantChanged
            ? 'System settings saved'
            : 'System settings are already up to date',
        'success',
      );
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      const detail = e.response?.data?.detail || e.message || 'Unknown error';
      if (inferenceSaved) {
        // Refresh baseline so UI reflects the AI settings that already persisted.
        settings.getSystem().then(({ data }) => {
          setConfig(data);
          setLocalConfig({
            confidence_threshold: data.confidence_threshold,
            retention_days: data.retention_days,
            model_name: data.model_name,
            precision: data.precision,
            input_size: data.input_size,
            resource_mode: data.resource_mode,
            timezone: data.timezone,
          });
        }).catch(() => {});
        addToast(`AI inference settings were saved, but tenant settings failed: ${detail}`, 'error');
      } else {
        addToast(detail || 'Failed to save system settings', 'error');
      }
    } finally {
      setSaving(false);
    }
  };

  const handleApplyRecommendation = async () => {
    setApplyingRecommendation(true);
    try {
      const { data } = await systemApi.applyModelRecommendation();
      const [{ data: nextConfig }, { data: nextRecommendation }] = await Promise.all([
        settings.getSystem(),
        systemApi.modelRecommendation(),
      ]);
      setConfig(nextConfig);
      setLocalConfig((current) => ({
        ...current,
        model_name: nextConfig.model_name,
        precision: nextConfig.precision,
        input_size: nextConfig.input_size,
        resource_mode: nextConfig.resource_mode,
      }));
      setModelRecommendation(nextRecommendation);
      refreshReadiness();
      addToast(
        `${data.model} installed and applied${data.restart_requested ? '; inference is restarting' : ''}`,
        'success',
      );
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      addToast(
        e.response?.data?.detail || e.message || 'Recommended model could not be installed',
        'error',
      );
    } finally {
      setApplyingRecommendation(false);
    }
  };

  const [toggleError, setToggleError] = useState<string | null>(null);
  const [toggleLoading, setToggleLoading] = useState<string | null>(null);

  const handleToggle = async (toggle: 'clip_saving' | 'detect_all') => {
    if (!config) return;
    const label = toggle === 'clip_saving' ? 'Clip saving' : 'Detect-all';
    const newVal = toggle === 'clip_saving' ? !config.clip_saving : !config.detect_all;
    setToggleError(null);
    setToggleLoading(toggle);
    try {
      if (toggle === 'clip_saving') {
        const response = await settings.toggleClipSaving(newVal);
        if (response.status === 202) {
          // Stopping recording is a footage change: it waits for owner sign-off.
          setFootageRefresh((n) => n + 1);
          return;
        }
      } else {
        const response = await settings.toggleDetectAll(newVal);
        if (response.status === 202) {
          setFootageRefresh((n) => n + 1);
          return;
        }
      }
      setConfig({ ...config, [toggle]: newVal });
      addToast(`${label} ${newVal ? 'enabled' : 'disabled'}`, 'success');
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      const msg = `Failed to toggle ${label}: ${e.response?.data?.detail || e.message || 'Unknown error'}`;
      setToggleError(msg);
      addToast(msg, 'error');
    } finally {
      setToggleLoading(null);
    }
  };

  if (loading) {
    return <div className="glass-card p-8 text-center text-slate-500">Loading system configuration...</div>;
  }

  if (loadError || !config) {
    return (
      <div role="alert" className="glass-card p-8 text-center space-y-3">
        <p className="text-sm text-red-400">{loadError || 'Could not load system configuration.'}</p>
        <button type="button" onClick={() => loadSystem()} className="btn-secondary text-xs">
          Retry
        </button>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-sm text-slate-400">AI inference and storage configuration</p>
        <button onClick={handleSave} disabled={saving || !isDirty} className="btn-primary text-xs py-2 flex items-center gap-1.5">
          {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <CheckCircle className="w-3.5 h-3.5" />}
          Save & Apply
        </button>
      </div>

      <Card variant="glass">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <CheckCircle className="w-4 h-4 text-horizon-500" /> Readiness Center
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="flex items-center justify-between gap-3">
            <p className={cn('text-sm font-medium', readiness?.ready ? 'text-emerald-400' : 'text-amber-400')}>
              {readiness?.ready ? 'Sentinel is ready for live operation' : 'Setup needs attention'}
            </p>
            <button onClick={refreshReadiness} className="btn-ghost text-xs py-1.5">Refresh</button>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
            {(readiness?.checks ?? []).map((check) => (
              <div key={check.key} className="rounded-lg border border-slate-700/60 bg-slate-900/30 p-3">
                <div className="flex items-start gap-2">
                  {check.ready
                    ? <Check className="w-4 h-4 text-emerald-400 mt-0.5" />
                    : <X className="w-4 h-4 text-amber-400 mt-0.5" />}
                  <div>
                    <p className="text-xs font-medium text-slate-300 capitalize">{check.key}: {check.detail}</p>
                    {check.action && <p className="text-xs text-amber-400 mt-1">{check.action}</p>}
                  </div>
                </div>
              </div>
            ))}
          </div>
          {continuity && (
            <p className="text-xs text-slate-500">
              Continuity ledger: {continuity.alert_stream.pending ?? 'unknown'} queued events,{' '}
              {continuity.notifications_pending} notifications pending, {continuity.webhooks_pending} webhooks pending,
              {' '}{continuity.alert_stream.dead_letter ?? 'unknown'} quarantined.
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <a href={systemApi.commissioningReportUrl} className="btn-ghost text-xs py-2 flex items-center gap-1.5">
              <Download className="w-3.5 h-3.5" /> Commissioning Report
            </a>
            <a href={systemApi.supportBundleUrl} className="btn-ghost text-xs py-2 flex items-center gap-1.5">
              <Download className="w-3.5 h-3.5" /> Sanitized Support Bundle
            </a>
          </div>
        </CardContent>
      </Card>

      {config.can_manage_appliance && modelRecommendation && (
        <Card variant="glass">
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <Sparkles className="w-4 h-4 text-horizon-500" /> Hardware-Aware AI
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div className="rounded-lg border border-slate-700/60 bg-slate-900/30 p-3">
                <p className="section-label">Current detector</p>
                <p className="mt-1 text-sm font-medium text-slate-200">
                  {modelRecommendation.current.model}
                  {' · '}{modelRecommendation.current.precision.toUpperCase()}
                  {' · '}{modelRecommendation.current.input_size}px
                </p>
                <p className="mt-1 text-xs text-slate-500">
                  {modelRecommendation.current.provisioned ? 'Verified and provisioned' : 'Provisioning incomplete'}
                </p>
              </div>
              <div className="rounded-lg border border-horizon-500/20 bg-horizon-500/5 p-3">
                <p className="section-label text-horizon-400">Recommended for this machine</p>
                <p className="mt-1 text-sm font-medium text-white">
                  {modelRecommendation.recommendation.label}
                  {' · '}{modelRecommendation.recommendation.precision.toUpperCase()}
                  {' · '}{modelRecommendation.recommendation.input_size}px
                </p>
                <p className="mt-1 text-xs text-slate-400">
                  {(modelRecommendation.recommendation.artifact_size_bytes / 1024 / 1024).toFixed(1)} MiB verified model
                  {' · '}{modelRecommendation.recommendation.resource_mode} mode
                </p>
              </div>
            </div>
            <div className="text-xs text-slate-400 space-y-1">
              <p>
                {modelRecommendation.hardware.gpu_name || modelRecommendation.hardware.device_model || 'No compatible NVIDIA CUDA GPU detected (inference paused)'}
                {modelRecommendation.hardware.gpu_memory_mb
                  ? ` · ${(modelRecommendation.hardware.gpu_memory_mb / 1024).toFixed(1)} GB VRAM`
                  : ''}
                {' · '}{modelRecommendation.hardware.system_memory_gb} GB system RAM
              </p>
              {modelRecommendation.recommendation.rationale.map((reason) => (
                <p key={reason} className="text-slate-500">• {reason}</p>
              ))}
            </div>
            <div className="flex items-center justify-between gap-3 rounded-lg border border-slate-700/60 bg-slate-900/20 p-3">
              <p className="text-xs text-slate-400">
                Sentinel downloads only the pinned official artifact, verifies its exact size and SHA-256,
                then requests a clean inference restart. Specialist modules remain separately gated.
              </p>
              <button
                onClick={handleApplyRecommendation}
                disabled={applyingRecommendation || modelRecommendation.recommendation.active}
                className={cn(
                  'btn-primary text-xs py-2 flex items-center gap-1.5 flex-shrink-0',
                  modelRecommendation.recommendation.active && 'opacity-60 cursor-not-allowed',
                )}
              >
                {applyingRecommendation
                  ? <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  : <Sparkles className="w-3.5 h-3.5" />}
                {modelRecommendation.recommendation.active
                  ? 'Best model active'
                  : modelRecommendation.recommendation.installed
                    ? 'Apply recommendation'
                    : 'Install & apply'}
              </button>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Pipeline Toggles */}
      <Card variant="glass">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Sliders className="w-4 h-4 text-horizon-500" /> Pipeline Controls
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          {toggleError && (
            <div className="rounded-lg px-4 py-3 text-sm text-red-400 animate-slide-in-up"
                 style={{ background: 'rgba(239, 68, 68, 0.08)', border: '1px solid rgba(239, 68, 68, 0.15)' }}>
              {toggleError}
            </div>
          )}
          <ToggleItem
            title="Save Alert Clips"
            description="Record 30-second video clips when alerts fire"
            enabled={config.clip_saving}
            onToggle={() => handleToggle('clip_saving')}
            loading={toggleLoading === 'clip_saving'}
          />
          <ToggleItem
            title="Detect All Objects"
            description="Alert on any person/vehicle even without zones configured"
            enabled={config.detect_all}
            onToggle={() => handleToggle('detect_all')}
            loading={toggleLoading === 'detect_all'}
          />
        </CardContent>
      </Card>

      <PendingFootageChanges refreshKey={footageRefresh} />

      {/* AI Configuration */}
      <Card variant="glass">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Cpu className="w-4 h-4 text-horizon-500" /> AI Inference
          </CardTitle>
        </CardHeader>
        <CardContent>
          {!config.can_manage_appliance && (
            <p className="mb-4 rounded-lg border border-slate-700 bg-slate-800/50 p-3 text-xs text-slate-400">
              Appliance-wide AI settings are read-only for tenant accounts.
            </p>
          )}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label htmlFor="system-confidence" className="section-label mb-1.5 block">Confidence Threshold</label>
              <div className="flex items-center gap-3">
                <input
                  id="system-confidence"
                  type="range"
                  min={0.1}
                  max={0.95}
                  step={0.05}
                  disabled={!config.can_manage_appliance}
                  value={localConfig.confidence_threshold ?? 0.5}
                  onChange={(e) => setLocalConfig({ ...localConfig, confidence_threshold: Number(e.target.value) })}
                  className="flex-1 accent-horizon-500 h-1.5"
                />
                <span className="text-sm font-mono text-horizon-400 w-12 text-right">
                  {((localConfig.confidence_threshold ?? 0.5) * 100).toFixed(0)}%
                </span>
              </div>
              <p className="text-xs text-slate-500 mt-1">Higher = fewer false alarms, may miss some events</p>
            </div>
            <div>
              <label htmlFor="system-model" className="section-label mb-1.5 block">Model</label>
              <select
                id="system-model"
                value={localConfig.model_name ?? 'yolov8s'}
                onChange={(e) => setLocalConfig({ ...localConfig, model_name: e.target.value })}
                disabled={!config.can_manage_appliance}
                className="input-field"
              >
                <option value="yolo11n">YOLO11n (Compact CUDA / Jetson Edge)</option>
                <option value="yolo11s">YOLO11s (Lightweight)</option>
                <option value="yolo11m">YOLO11m (Performance)</option>
                <option value="yolo11l">YOLO11l (High accuracy)</option>
                <option value="yolo11x">YOLO11x (Maximum detector accuracy)</option>
                <option value="yolov8n">YOLOv8n (Fastest, least accurate)</option>
                <option value="yolov8s">YOLOv8s (Balanced)</option>
                <option value="yolov8m">YOLOv8m (More accurate, slower)</option>
              </select>
            </div>
            <div>
              <label htmlFor="system-precision" className="section-label mb-1.5 block">Precision</label>
              <select
                id="system-precision"
                value={localConfig.precision ?? 'fp16'}
                onChange={(e) => setLocalConfig({ ...localConfig, precision: e.target.value })}
                disabled={!config.can_manage_appliance}
                className="input-field"
              >
                <option value="fp16">FP16 (Recommended for NVIDIA GPUs)</option>
                <option value="fp32">FP32 (Higher precision, slower)</option>
                <option value="int8">INT8 (Fastest, lower precision)</option>
              </select>
            </div>
            <div>
              <label htmlFor="system-input-size" className="section-label mb-1.5 block">Input Resolution</label>
              <select
                id="system-input-size"
                value={localConfig.input_size ?? 640}
                onChange={(e) => setLocalConfig({ ...localConfig, input_size: Number(e.target.value) })}
                disabled={!config.can_manage_appliance}
                className="input-field"
              >
                <option value={320}>320px (Fast)</option>
                <option value={480}>480px (Balanced)</option>
                <option value={640}>640px (Default)</option>
              </select>
            </div>
            <div>
              <label htmlFor="system-resource-mode" className="section-label mb-1.5 block">Edge Resource Mode</label>
              <select
                id="system-resource-mode"
                value={localConfig.resource_mode ?? 'balanced'}
                onChange={(e) => setLocalConfig({
                  ...localConfig,
                  resource_mode: e.target.value as SystemConfig['resource_mode'],
                })}
                disabled={!config.can_manage_appliance}
                className="input-field"
              >
                <option value="efficiency">Efficiency (coolest, lowest power)</option>
                <option value="balanced">Balanced (recommended)</option>
                <option value="detail">Detail (maximum frame sampling)</option>
              </select>
              <p className="text-xs text-slate-500 mt-1">Thermal safety can automatically reduce this mode.</p>
            </div>
          </div>
        </CardContent>
      </Card>

      {/* Storage */}
      <Card variant="glass">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <HardDrive className="w-4 h-4 text-horizon-500" /> Storage
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label htmlFor="system-retention" className="section-label mb-1.5 block">Clip Retention (Days)</label>
              <input
                id="system-retention"
                type="number"
                min={7}
                max={365}
                value={localConfig.retention_days ?? 30}
                onChange={(e) => setLocalConfig({ ...localConfig, retention_days: Number(e.target.value) })}
                className="input-field"
              />
              <p className="text-xs text-slate-500 mt-1">Clips older than this are automatically deleted (minimum 7). Shortening it needs owner approval.</p>
            </div>
            <div>
              <p className="section-label mb-1.5">Storage Quota</p>
              <div className="input-field flex items-center gap-2 cursor-not-allowed opacity-60">
                <Lock className="w-3.5 h-3.5 text-slate-500" />
                <span>{config.storage_quota_gb} GB</span>
              </div>
              <p className="text-xs text-slate-500 mt-1">Contact Horizon Services to change</p>
            </div>
            <div>
              <label htmlFor="system-timezone" className="section-label mb-1.5 block">Schedule Timezone</label>
              <input
                id="system-timezone"
                type="text"
                value={localConfig.timezone ?? 'UTC'}
                onChange={(e) => setLocalConfig({ ...localConfig, timezone: e.target.value })}
                placeholder="America/New_York"
                className="input-field"
              />
              <p className="text-xs text-slate-500 mt-1">IANA name used by monitoring schedules</p>
            </div>
          </div>
        </CardContent>
      </Card>

      <div className="text-xs text-slate-600 px-1">
        Changes to AI inference settings require a pipeline restart to take effect.
      </div>
    </div>
  );
}

// ============================================================================
// ACCOUNT TAB
// ============================================================================
function AccountTab() {
  const [account, setAccount] = useState<AccountInfo | null>(null);
  const [currentUser, setCurrentUser] = useState<AuthenticatedUser | null>(null);
  const [systemInfo, setSystemInfo] = useState<SystemInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  const loadAccount = useCallback(() => {
    setLoading(true);
    setLoadError(null);
    settings.getAccount().then(({ data }) => {
      setAccount(data);
      setLoading(false);
    }).catch((err: unknown) => {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      setLoadError(e.response?.data?.detail || e.message || 'Could not load account information.');
      setLoading(false);
    });
  }, []);

  useEffect(() => {
    let active = true;
    settings.getAccount().then(({ data }) => {
      if (!active) return;
      setAccount(data);
      setLoading(false);
    }).catch((err: unknown) => {
      if (!active) return;
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      setLoadError(e.response?.data?.detail || e.message || 'Could not load account information.');
      setLoading(false);
    });
    auth.me().then(({ data }) => {
      if (active) setCurrentUser(data);
    }).catch(() => {
      if (active) setCurrentUser(null);
    });
    systemApi.info().then(({ data }) => {
      if (active) setSystemInfo(data);
    }).catch(() => {
      if (active) setSystemInfo(null);
    });
    return () => {
      active = false;
    };
  }, []);

  if (loading) {
    return <div className="glass-card p-8 text-center text-slate-500">Loading account information...</div>;
  }

  if (loadError || !account) {
    return (
      <div role="alert" className="glass-card p-8 text-center space-y-3">
        <p className="text-sm text-red-400">{loadError || 'Could not load account information.'}</p>
        <button type="button" onClick={loadAccount} className="btn-secondary text-xs">
          Retry
        </button>
      </div>
    );
  }

  const canManageTeam = Boolean(
    currentUser && (currentUser.role === 'owner' || currentUser.is_platform_admin),
  );

  return (
    <div className="space-y-4">
      <Card variant="glass">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Shield className="w-4 h-4 text-horizon-500" /> Account Information
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="rounded-lg p-4" style={{ background: 'rgba(245, 158, 11, 0.04)', border: '1px solid rgba(245, 158, 11, 0.1)' }}>
            <div className="flex items-start gap-3">
              <Lock className="w-4 h-4 text-horizon-500 mt-0.5" />
              <div>
                <p className="text-sm font-medium text-horizon-300">Protected Information</p>
                <p className="text-xs text-slate-400 mt-1">
                  The following fields can only be modified by contacting Horizon Services.
                  This ensures the security and integrity of your subscription.
                </p>
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <ReadOnlyField label="Business Name" value={account.tenant_name} />
            <ReadOnlyField label="Subscription Tier" value={account.subscription_tier.charAt(0).toUpperCase() + account.subscription_tier.slice(1)} />
            <ReadOnlyField label="Storage Quota" value={`${account.storage_quota_gb} GB`} />
            <ReadOnlyField label="User Email" value={account.user_email} />
            <ReadOnlyField label="User Role" value={account.user_role.charAt(0).toUpperCase() + account.user_role.slice(1)} />
          </div>
        </CardContent>
      </Card>

      {canManageTeam && currentUser && (
        <TeamAccountsCard currentUser={currentUser} />
      )}

      {/* Contact Horizon Services */}
      <Card variant="glass">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <ExternalLink className="w-4 h-4 text-horizon-500" /> Need Changes?
          </CardTitle>
        </CardHeader>
        <CardContent>
          <p className="text-sm text-slate-400 mb-4">
            To update your subscription, business information, system location, or add-ons,
            please contact our support team.
          </p>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div className="rounded-lg p-4" style={{ background: 'rgba(12, 17, 29, 0.5)', border: '1px solid rgba(42, 53, 72, 0.4)' }}>
              <p className="section-label mb-1">Email</p>
              <p className="text-sm text-slate-200 font-medium">{account.support_contact}</p>
            </div>
            <div className="rounded-lg p-4" style={{ background: 'rgba(12, 17, 29, 0.5)', border: '1px solid rgba(42, 53, 72, 0.4)' }}>
              <p className="section-label mb-1">Phone</p>
              <p className="text-sm text-slate-200 font-medium">{account.support_phone}</p>
            </div>
          </div>
        </CardContent>
      </Card>

      {/* About */}
      <Card variant="glass">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Info className="w-4 h-4 text-horizon-500" /> About
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className="text-sm text-slate-400 space-y-1">
            <p className="font-display font-semibold text-slate-200">
              Sentinel by Horizon {systemInfo ? `v${systemInfo.version}` : ''}
            </p>
            <p>{systemInfo?.hardware_profile || 'Detecting system hardware...'}</p>
            <p>Edge AI Surveillance & Business Analytics</p>
            <p className="pt-2 text-xs text-slate-600">A product of Horizon Services</p>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

function extractUserError(err: unknown, fallback: string): string {
  const e = err as {
    response?: { data?: { detail?: string | Array<{ msg?: string }> } };
    message?: string;
  };
  const detail = e.response?.data?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    return detail
      .map((item) => (item.msg || '').replace(/^Value error,\s*/i, ''))
      .filter(Boolean)
      .join('. ') || fallback;
  }
  return e.message || fallback;
}

function TeamAccountsCard({ currentUser }: { currentUser: AuthenticatedUser }) {
  const { addToast } = useOptionalToast();
  const [userList, setUserList] = useState<ManagedUser[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [role, setRole] = useState<'owner' | 'admin' | 'viewer'>('viewer');
  const [creating, setCreating] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [busyUserId, setBusyUserId] = useState<number | null>(null);

  const fetchUsers = useCallback(async () => {
    const { data } = await usersApi.list();
    return data;
  }, []);

  const loadUsers = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const data = await fetchUsers();
      setUserList(data);
    } catch (err: unknown) {
      setLoadError(extractUserError(err, 'Failed to load user accounts'));
    } finally {
      setLoading(false);
    }
  }, [fetchUsers]);

  useEffect(() => {
    let active = true;
    fetchUsers()
      .then((data) => {
        if (!active) return;
        setUserList(data);
        setLoadError(null);
      })
      .catch((err: unknown) => {
        if (active) setLoadError(extractUserError(err, 'Failed to load user accounts'));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [fetchUsers]);

  const hasActiveOwner = userList.some((u) => u.is_active && u.role === 'owner');
  const effectiveRole: 'owner' | 'admin' | 'viewer' =
    hasActiveOwner && role === 'owner' ? 'viewer' : role;

  const handleCreateUser = async (e: FormEvent) => {
    e.preventDefault();
    if (!email.trim() || !password) return;
    setCreating(true);
    setFormError(null);
    try {
      await usersApi.create({
        email: email.trim(),
        password,
        role: effectiveRole,
      });
      setEmail('');
      setPassword('');
      setRole('viewer');
      addToast('User account created', 'success');
      await loadUsers();
    } catch (err: unknown) {
      const msg = extractUserError(err, 'Failed to create user account');
      setFormError(msg);
      addToast(msg, 'error');
    } finally {
      setCreating(false);
    }
  };

  const handleRoleChange = async (target: ManagedUser, nextRole: string) => {
    if (nextRole === target.role) return;
    setBusyUserId(target.id);
    try {
      await usersApi.update(target.id, { role: nextRole });
      addToast(`Updated role for ${target.email}`, 'success');
      await loadUsers();
    } catch (err: unknown) {
      addToast(extractUserError(err, 'Failed to update user role'), 'error');
    } finally {
      setBusyUserId(null);
    }
  };

  const handleToggleActive = async (target: ManagedUser, nextActive: boolean) => {
    setBusyUserId(target.id);
    try {
      await usersApi.update(target.id, { is_active: nextActive });
      addToast(
        nextActive
          ? `Reactivated ${target.email}`
          : `Deactivated ${target.email}`,
        'success',
      );
      await loadUsers();
    } catch (err: unknown) {
      addToast(extractUserError(err, 'Failed to update account status'), 'error');
    } finally {
      setBusyUserId(null);
    }
  };

  return (
    <Card variant="glass">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Users className="w-4 h-4 text-horizon-500" /> Team &amp; User Accounts
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        <div
          className="rounded-lg p-3 text-xs text-slate-300"
          style={{ background: 'rgba(15, 22, 35, 0.55)', border: '1px solid rgba(42, 53, 72, 0.5)' }}
        >
          {hasActiveOwner ? (
            <span>
              Create <strong className="text-slate-100">Admin</strong> or{' '}
              <strong className="text-slate-100">Viewer</strong> accounts below. Promoting a second{' '}
              <strong className="text-slate-100">Owner</strong> uses{' '}
              <strong className="text-horizon-300">Dual-Control Footage Owners</strong> (under System &rarr; Footage Changes)
              so existing owners approve shared footage custody.
            </span>
          ) : (
            <span>
              No active tenant <strong className="text-slate-100">Owner</strong> exists yet. You may bootstrap the
              initial <strong className="text-horizon-300">Owner</strong> account below; adding a second owner afterwards
              uses <strong className="text-horizon-300">Dual-Control Footage Owners</strong>.
            </span>
          )}
        </div>

        <form
          onSubmit={handleCreateUser}
          aria-label="Create user account"
          className="rounded-lg border border-slate-800 bg-slate-950/40 p-4 space-y-3"
        >
          <p className="text-xs font-semibold uppercase tracking-wider text-slate-300 flex items-center gap-1.5">
            <UserPlus className="w-3.5 h-3.5 text-horizon-400" aria-hidden="true" />
            Add User Account
          </p>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div>
              <label htmlFor="team-user-email" className="section-label mb-1.5 block">
                Email
              </label>
              <input
                id="team-user-email"
                name="email"
                type="email"
                autoComplete="off"
                spellCheck={false}
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="operator@example.com"
                className="input-field text-sm"
                required
              />
            </div>
            <div>
              <label htmlFor="team-user-password" className="section-label mb-1.5 block">
                Temporary Password
              </label>
              <input
                id="team-user-password"
                name="password"
                type="password"
                autoComplete="new-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="12+ chars, upper/lower/digit/symbol"
                className="input-field text-sm"
                required
              />
            </div>
            <div>
              <label htmlFor="team-user-role" className="section-label mb-1.5 block">
                Role
              </label>
              <select
                id="team-user-role"
                name="role"
                value={effectiveRole}
                onChange={(e) => setRole(e.target.value as 'owner' | 'admin' | 'viewer')}
                className="input-field text-sm"
              >
                {!hasActiveOwner && (
                  <option value="owner">Owner (initial tenant owner)</option>
                )}
                <option value="admin">Admin</option>
                <option value="viewer">Viewer</option>
              </select>
            </div>
          </div>

          {formError && (
            <div
              role="alert"
              className="rounded-lg border border-red-500/25 bg-red-500/10 px-3 py-2 text-xs text-red-300"
            >
              {formError}
            </div>
          )}

          <div className="flex items-center justify-between gap-2 flex-wrap">
            <p className="text-xs text-slate-500">
              New accounts require a private password rotation on first sign-in.
            </p>
            <button
              type="submit"
              disabled={creating || !email.trim() || !password}
              className="btn-primary text-xs py-2 flex items-center gap-1.5 disabled:opacity-50"
            >
              {creating ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
              ) : (
                <UserPlus className="w-3.5 h-3.5" aria-hidden="true" />
              )}
              Create User
            </button>
          </div>
        </form>

        {loading ? (
          <div className="py-6 text-center text-xs text-slate-500 flex items-center justify-center gap-2">
            <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
            Loading user accounts...
          </div>
        ) : loadError ? (
          <div role="alert" className="rounded-lg border border-red-500/25 bg-red-500/10 px-4 py-3 text-xs text-red-300">
            {loadError}
          </div>
        ) : (
          <div
            tabIndex={0}
            role="region"
            aria-label="Team user accounts"
            className="overflow-x-auto rounded-lg border border-slate-800"
          >
            <table className="w-full text-left text-xs text-slate-300">
              <thead className="bg-slate-900/80 text-[11px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th scope="col" className="px-3 py-2.5">Email</th>
                  <th scope="col" className="px-3 py-2.5">Role</th>
                  <th scope="col" className="px-3 py-2.5">Status</th>
                  <th scope="col" className="px-3 py-2.5 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/80">
                {userList.map((u) => {
                  const isSelf = u.id === currentUser.id;
                  const isBusy = busyUserId === u.id;
                  const canEditRole =
                    u.is_active && !isSelf && u.role !== 'owner' && !u.is_platform_admin;
                  return (
                    <tr key={u.id} className="bg-slate-950/30">
                      <th scope="row" className="px-3 py-2.5 font-medium text-slate-200 whitespace-nowrap">
                        <div className="flex items-center gap-2">
                          <span>{u.email}</span>
                          {isSelf && <Badge variant="info">You</Badge>}
                          {u.is_platform_admin && <Badge variant="medium">Platform Admin</Badge>}
                        </div>
                      </th>
                      <td className="px-3 py-2.5 whitespace-nowrap">
                        {canEditRole ? (
                          <select
                            aria-label={`Role for ${u.email}`}
                            value={u.role}
                            disabled={isBusy}
                            onChange={(e) => void handleRoleChange(u, e.target.value)}
                            className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-slate-200"
                          >
                            <option value="admin">Admin</option>
                            <option value="viewer">Viewer</option>
                          </select>
                        ) : (
                          <span className="capitalize text-slate-300">{u.role}</span>
                        )}
                      </td>
                      <td className="px-3 py-2.5 whitespace-nowrap">
                        <Badge variant={u.is_active ? 'success' : 'offline'}>
                          {u.is_active ? 'Active' : 'Inactive'}
                        </Badge>
                      </td>
                      <td className="px-3 py-2.5 text-right whitespace-nowrap">
                        {u.is_active ? (
                          <button
                            type="button"
                            disabled={isSelf || isBusy}
                            aria-label={`Deactivate ${u.email}`}
                            onClick={() => void handleToggleActive(u, false)}
                            className={cn(
                              'inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-xs font-medium transition-colors',
                              isSelf
                                ? 'cursor-not-allowed text-slate-600'
                                : 'text-red-400 hover:bg-red-500/10',
                            )}
                          >
                            {isBusy ? (
                              <Loader2 className="w-3 h-3 animate-spin" aria-hidden="true" />
                            ) : (
                              <UserX className="w-3 h-3" aria-hidden="true" />
                            )}
                            Deactivate
                          </button>
                        ) : (
                          <button
                            type="button"
                            disabled={isBusy}
                            aria-label={`Reactivate ${u.email}`}
                            onClick={() => void handleToggleActive(u, true)}
                            className="inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-xs font-medium text-emerald-400 hover:bg-emerald-500/10 transition-colors"
                          >
                            {isBusy && <Loader2 className="w-3 h-3 animate-spin" aria-hidden="true" />}
                            Reactivate
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

// ============================================================================
// PASSWORD TAB
// ============================================================================
function PasswordTab({ onDirtyChange }: { onDirtyChange: DirtyChangeHandler }) {
  const { addToast } = useToast();
  const navigate = useNavigate();
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [saving, setSaving] = useState(false);
  const [result, setResult] = useState<{ success: boolean; message: string } | null>(null);

  const validation = checkPasswordPolicy(newPassword);
  const passwordsMatch = newPassword === confirmPassword && newPassword.length > 0;
  const passwordChanged = newPassword.length > 0 && newPassword !== currentPassword;
  const allValid = passwordPolicyIsValid(validation) && passwordsMatch && passwordChanged;
  const isDirty = Boolean(currentPassword || newPassword || confirmPassword);

  useEffect(() => {
    onDirtyChange(isDirty);
  }, [isDirty, onDirtyChange]);

  const handleSubmit = async () => {
    if (!allValid) return;
    setSaving(true);
    setResult(null);
    try {
      await settings.changePassword(currentPassword, newPassword);
      onDirtyChange(false);
      setCurrentPassword('');
      setNewPassword('');
      setConfirmPassword('');
      navigate('/login?password-changed=1', { replace: true });
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } } };
      const msg = err.response?.data?.detail || 'Failed to change password';
      setResult({ success: false, message: msg });
      addToast(msg, 'error');
    } finally {
      setSaving(false);
    }
  };

  const rules = [
    ...PASSWORD_RULE_LABELS.map((rule) => ({
      key: rule.key,
      label: rule.label,
      met: validation[rule.key],
    })),
    { key: 'password_changed', label: 'Different from the current password', met: passwordChanged },
    { key: 'passwords_match', label: 'Passwords match', met: passwordsMatch },
  ];

  return (
    <div className="space-y-4">
      <Card variant="glass">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Key className="w-4 h-4 text-horizon-500" /> Change Password
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <div>
            <label htmlFor="settings-current-password" className="section-label mb-1.5 block">Current Password</label>
            <input id="settings-current-password" type="password" autoComplete="current-password" value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)}
              className="input-field" placeholder="Enter current password" />
          </div>
          <div>
            <label htmlFor="settings-new-password" className="section-label mb-1.5 block">New Password</label>
            <input id="settings-new-password" type="password" autoComplete="new-password" value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              className="input-field" placeholder="Enter new password" />
          </div>
          <div>
            <label htmlFor="settings-confirm-password" className="section-label mb-1.5 block">Confirm New Password</label>
            <input id="settings-confirm-password" type="password" autoComplete="new-password" value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              className="input-field" placeholder="Confirm new password" />
          </div>

          {/* Live validation checklist */}
          {newPassword.length > 0 && (
            <div className="rounded-lg p-4 space-y-2 animate-slide-in-up"
                 style={{ background: 'rgba(12, 17, 29, 0.5)', border: '1px solid rgba(42, 53, 72, 0.4)' }}>
              <p className="section-label mb-2">Password Requirements</p>
              {rules.map((rule) => (
                <div key={rule.key} className="flex items-center gap-2 text-sm">
                  {rule.met ? (
                    <Check className="w-4 h-4 text-emerald-400 flex-shrink-0" />
                  ) : (
                    <X className="w-4 h-4 text-red-400 flex-shrink-0" />
                  )}
                  <span className={rule.met ? 'text-emerald-400' : 'text-red-400'}>
                    {rule.label}
                  </span>
                </div>
              ))}
            </div>
          )}

          {result && (
            <div className={cn('rounded-lg px-4 py-3 text-sm animate-slide-in-up',
              result.success ? 'text-emerald-400' : 'text-red-400')}
              style={{
                background: result.success ? 'rgba(52, 211, 153, 0.08)' : 'rgba(239, 68, 68, 0.08)',
                border: `1px solid ${result.success ? 'rgba(52, 211, 153, 0.15)' : 'rgba(239, 68, 68, 0.15)'}`,
              }}>
              {result.message}
            </div>
          )}

          <button
            onClick={handleSubmit}
            disabled={!allValid || saving || !currentPassword}
            className="btn-primary text-xs py-2.5 flex items-center gap-1.5"
          >
            {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Key className="w-3.5 h-3.5" />}
            Change Password
          </button>
        </CardContent>
      </Card>
    </div>
  );
}

// ============================================================================
// NOTIFICATION PREFERENCES TAB
// ============================================================================
function NotificationPreferencesTab({ onDirtyChange }: { onDirtyChange: DirtyChangeHandler }) {
  const { addToast } = useToast();
  const [prefs, setPrefs] = useState<NotificationTypePrefs | null>(null);
  const [savedPrefs, setSavedPrefs] = useState<NotificationTypePrefs | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const loadPrefs = useCallback(() => {
    setLoading(true);
    setLoadError(null);
    settings.getNotificationTypes().then(({ data }) => {
      setPrefs(data);
      setSavedPrefs(data);
      setLoading(false);
    }).catch((err: unknown) => {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      setLoadError(e.response?.data?.detail || e.message || 'Could not load notification preferences.');
      setLoading(false);
    });
  }, []);

  useEffect(() => {
    let active = true;
    settings.getNotificationTypes().then(({ data }) => {
      if (!active) return;
      setPrefs(data);
      setSavedPrefs(data);
      setLoading(false);
    }).catch((err: unknown) => {
      if (!active) return;
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      setLoadError(e.response?.data?.detail || e.message || 'Could not load notification preferences.');
      setLoading(false);
    });
    return () => {
      active = false;
    };
  }, []);

  const isDirty = (
    prefs !== null
    && savedPrefs !== null
    && JSON.stringify(prefs) !== JSON.stringify(savedPrefs)
  );
  useEffect(() => {
    onDirtyChange(isDirty);
  }, [isDirty, onDirtyChange]);

  const handleSave = async () => {
    if (!prefs) return;
    setSaving(true);
    try {
      await settings.updateNotificationTypes(prefs);
      setSavedPrefs(prefs);
      addToast('Alert preferences saved', 'success');
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      addToast(e.response?.data?.detail || e.message || 'Failed to save preferences', 'error');
    } finally {
      setSaving(false);
    }
  };

  const toggle = (key: keyof NotificationTypePrefs) => {
    if (!prefs) return;
    setPrefs({ ...prefs, [key]: !prefs[key] });
  };

  if (loading) {
    return <div className="glass-card p-8 text-center text-slate-500">Loading preferences...</div>;
  }

  if (loadError || !prefs) {
    return (
      <div role="alert" className="glass-card p-8 text-center space-y-3">
        <p className="text-sm text-red-400">{loadError || 'Could not load notification preferences.'}</p>
        <button type="button" onClick={loadPrefs} className="btn-secondary text-xs">
          Retry
        </button>
      </div>
    );
  }

  const sections = [
    {
      title: 'Security Alerts',
      desc: 'Choose which alert severity levels trigger notifications',
      icon: Bell,
      items: [
        { key: 'alert_critical' as const, label: 'Critical Alerts', desc: 'Critical safety or security events requiring immediate review' },
        { key: 'alert_high' as const, label: 'High Alerts', desc: 'Significant events requiring attention' },
        { key: 'alert_medium' as const, label: 'Medium Alerts', desc: 'Notable events, delayed notification (30s)' },
        { key: 'alert_low' as const, label: 'Low Alerts', desc: 'Minor events for review' },
        { key: 'alert_info' as const, label: 'Info Alerts', desc: 'Informational events (high volume)' },
      ],
    },
    {
      title: 'System Events',
      desc: 'Hardware and infrastructure notifications',
      icon: Cpu,
      items: [
        { key: 'camera_online' as const, label: 'Camera Online', desc: 'When a camera comes back online' },
        { key: 'camera_offline' as const, label: 'Camera Offline', desc: 'When a camera goes offline' },
        { key: 'system_error' as const, label: 'System Errors', desc: 'API errors and service failures' },
        { key: 'system_warning' as const, label: 'System Warnings', desc: 'Non-critical system warnings' },
        { key: 'disk_space_low' as const, label: 'Disk Space Low', desc: 'Storage running below 20%' },
        { key: 'gpu_temp_high' as const, label: 'GPU Temperature High', desc: 'GPU exceeds safe operating temperature' },
      ],
    },
    {
      title: 'Account Events',
      desc: 'Security and account activity notifications',
      icon: Shield,
      items: [
        { key: 'password_changed' as const, label: 'Password Changed', desc: 'When your password is changed' },
        { key: 'settings_changed' as const, label: 'Settings Changed', desc: 'When any system setting is modified' },
        { key: 'login_from_new_ip' as const, label: 'Login from New IP', desc: 'When someone logs in from an unrecognized IP' },
      ],
    },
  ];

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-sm text-slate-400">Choose which notifications you want to receive</p>
        <button onClick={handleSave} disabled={saving || !isDirty} className="btn-primary text-xs py-2 flex items-center gap-1.5">
          {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <CheckCircle className="w-3.5 h-3.5" />}
          Save Preferences
        </button>
      </div>

      {sections.map((section) => (
        <Card key={section.title} variant="glass">
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <section.icon className="w-4 h-4 text-horizon-500" /> {section.title}
            </CardTitle>
            <p className="text-xs text-slate-500 mt-1">{section.desc}</p>
          </CardHeader>
          <CardContent className="space-y-2">
            {section.items.map((item) => (
              <div key={item.key} className="flex items-center justify-between rounded-lg p-3"
                   style={{ background: 'rgba(12, 17, 29, 0.3)', border: '1px solid rgba(42, 53, 72, 0.3)' }}>
                <div>
                  <span className="text-sm font-medium text-slate-200">{item.label}</span>
                  <p className="text-xs text-slate-500 mt-0.5">{item.desc}</p>
                </div>
                <ToggleSwitch enabled={prefs[item.key]} label={item.label} onToggle={() => toggle(item.key)} />
              </div>
            ))}
          </CardContent>
        </Card>
      ))}
    </div>
  );
}

// ============================================================================
// SHARED COMPONENTS
// ============================================================================

function ReadOnlyField({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <p className="section-label mb-1.5">{label}</p>
      <div className="input-field flex items-center gap-2 cursor-not-allowed opacity-60">
        <Lock className="w-3 h-3 text-slate-500 flex-shrink-0" />
        <span className="truncate">{value}</span>
      </div>
    </div>
  );
}

function ToggleItem({ title, description, enabled, onToggle, loading }: {
  title: string; description: string; enabled: boolean; onToggle: () => void; loading?: boolean;
}) {
  return (
    <div className="flex items-center justify-between rounded-lg p-4"
         style={{ background: 'rgba(12, 17, 29, 0.3)', border: '1px solid rgba(42, 53, 72, 0.3)' }}>
      <div>
        <span className="text-sm font-medium text-slate-200">{title}</span>
        <p className="text-xs text-slate-500 mt-0.5">{description}</p>
      </div>
      {loading ? (
        <Loader2 className="w-5 h-5 text-horizon-400 animate-spin" />
      ) : (
        <ToggleSwitch enabled={enabled} label={title} onToggle={onToggle} />
      )}
    </div>
  );
}

function ToggleSwitch({
  enabled,
  onToggle,
  label,
}: {
  enabled: boolean;
  onToggle: () => void;
  label: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={enabled}
      aria-label={label}
      onClick={onToggle}
      className={cn(
        'w-11 h-6 rounded-full transition-all duration-200 relative flex-shrink-0',
      )}
      style={{
        background: enabled
          ? 'linear-gradient(135deg, #f59e0b 0%, #d97706 100%)'
          : 'rgba(42, 53, 72, 0.8)',
      }}
    >
      <span className={cn(
        'absolute top-0.5 w-5 h-5 rounded-full shadow-sm transition-all duration-200',
        enabled ? 'left-[22px] bg-white' : 'left-0.5 bg-slate-400'
      )} />
    </button>
  );
}
