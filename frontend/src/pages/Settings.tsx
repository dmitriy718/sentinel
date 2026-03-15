import { useEffect, useState, type FormEvent } from 'react';
import {
  Camera, Plus, Bell, Info, Mail, MessageSquare, Send, Phone,
  Cpu, HardDrive, Sliders, Shield, CheckCircle,
  Loader2, ChevronDown, ChevronUp, ExternalLink, Lock
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Badge, StatusDot } from '@/components/ui/Badge';
import {
  cameras as camerasApi, settings, type Camera as CameraType,
  type NotificationPrefs, type SystemConfig, type AccountInfo,
} from '@/lib/api';

type SettingsTab = 'cameras' | 'notifications' | 'system' | 'account';

export default function Settings() {
  const [activeTab, setActiveTab] = useState<SettingsTab>('cameras');

  const tabs: { key: SettingsTab; label: string; icon: typeof Camera }[] = [
    { key: 'cameras', label: 'Cameras', icon: Camera },
    { key: 'notifications', label: 'Notifications', icon: Bell },
    { key: 'system', label: 'System', icon: Sliders },
    { key: 'account', label: 'Account', icon: Shield },
  ];

  return (
    <div className="space-y-6 animate-fade-in max-w-5xl">
      <div>
        <h1 className="text-2xl font-display font-bold text-white">Settings</h1>
        <p className="text-sm text-slate-400 mt-1">Configure your Sentinel system</p>
      </div>

      {/* Tab Navigation */}
      <div className="flex gap-1 p-1 rounded-xl" style={{ background: 'rgba(15, 22, 35, 0.6)', border: '1px solid rgba(42, 53, 72, 0.4)' }}>
        {tabs.map((tab) => (
          <button
            key={tab.key}
            onClick={() => setActiveTab(tab.key)}
            className={cn(
              'flex items-center gap-2 px-4 py-2.5 rounded-lg text-sm font-medium transition-all duration-200 flex-1 justify-center',
              activeTab === tab.key
                ? 'text-horizon-400'
                : 'text-slate-500 hover:text-slate-300'
            )}
            style={activeTab === tab.key ? {
              background: 'rgba(245, 158, 11, 0.08)',
              boxShadow: 'inset 0 0 0 1px rgba(245, 158, 11, 0.12)',
            } : {}}
          >
            <tab.icon className="w-4 h-4" />
            <span className="hidden sm:inline">{tab.label}</span>
          </button>
        ))}
      </div>

      {/* Tab Content */}
      <div className="animate-fade-in">
        {activeTab === 'cameras' && <CamerasTab />}
        {activeTab === 'notifications' && <NotificationsTab />}
        {activeTab === 'system' && <SystemTab />}
        {activeTab === 'account' && <AccountTab />}
      </div>
    </div>
  );
}

// ============================================================================
// CAMERAS TAB
// ============================================================================
function CamerasTab() {
  const [cameraList, setCameraList] = useState<CameraType[]>([]);
  const [showAddCamera, setShowAddCamera] = useState(false);
  const [newCamera, setNewCamera] = useState({ name: '', source_type: 'usb', source_uri: '' });

  const fetchCameras = () => {
    camerasApi.list().then(({ data }) => setCameraList(data));
  };

  useEffect(() => { fetchCameras(); }, []);

  const handleAddCamera = async (e: FormEvent) => {
    e.preventDefault();
    await camerasApi.create(newCamera);
    setNewCamera({ name: '', source_type: 'usb', source_uri: '' });
    setShowAddCamera(false);
    fetchCameras();
  };

  return (
    <div className="space-y-4">
      <Card variant="glass">
        <CardHeader className="flex flex-row items-center justify-between">
          <CardTitle className="flex items-center gap-2">
            <Camera className="w-4 h-4 text-horizon-500" /> Camera Management
          </CardTitle>
          <button
            onClick={() => setShowAddCamera(!showAddCamera)}
            className="btn-primary text-xs flex items-center gap-1.5 py-2"
          >
            <Plus className="w-3.5 h-3.5" /> Add Camera
          </button>
        </CardHeader>
        <CardContent className="space-y-3">
          {showAddCamera && (
            <form onSubmit={handleAddCamera} className="rounded-lg p-4 space-y-3 animate-slide-in-up"
                  style={{ background: 'rgba(12, 17, 29, 0.5)', border: '1px solid rgba(42, 53, 72, 0.5)' }}>
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                <div>
                  <label className="section-label mb-1.5 block">Name</label>
                  <input type="text" value={newCamera.name}
                    onChange={(e) => setNewCamera({ ...newCamera, name: e.target.value })}
                    placeholder="Front Door" className="input-field" required />
                </div>
                <div>
                  <label className="section-label mb-1.5 block">Type</label>
                  <select value={newCamera.source_type}
                    onChange={(e) => setNewCamera({ ...newCamera, source_type: e.target.value })}
                    className="input-field">
                    <option value="usb">USB</option>
                    <option value="csi">CSI</option>
                    <option value="rtsp">RTSP</option>
                  </select>
                </div>
                <div>
                  <label className="section-label mb-1.5 block">Source URI</label>
                  <input type="text" value={newCamera.source_uri}
                    onChange={(e) => setNewCamera({ ...newCamera, source_uri: e.target.value })}
                    placeholder="/dev/video0" className="input-field" required />
                </div>
              </div>
              <div className="flex gap-2 justify-end">
                <button type="button" onClick={() => setShowAddCamera(false)} className="btn-ghost text-xs">Cancel</button>
                <button type="submit" className="btn-primary text-xs py-2">Save Camera</button>
              </div>
            </form>
          )}

          {cameraList.length === 0 ? (
            <div className="text-center py-10">
              <Camera className="w-10 h-10 text-slate-700 mx-auto mb-3" />
              <p className="text-slate-400 font-medium">No cameras configured</p>
              <p className="text-slate-500 text-xs mt-1">Click "Add Camera" to get started</p>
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
                  <Badge variant={cam.is_enabled ? 'success' : 'info'}>
                    {cam.is_enabled ? 'Enabled' : 'Disabled'}
                  </Badge>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

// ============================================================================
// NOTIFICATIONS TAB
// ============================================================================
function NotificationsTab() {
  const [prefs, setPrefs] = useState<NotificationPrefs>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState<string | null>(null);
  const [testResult, setTestResult] = useState<{ channel: string; success: boolean } | null>(null);
  const [expandedChannel, setExpandedChannel] = useState<string | null>(null);

  useEffect(() => {
    settings.getNotifications().then(({ data }) => {
      setPrefs(data);
      setLoading(false);
    }).catch(() => setLoading(false));
  }, []);

  const handleSave = async () => {
    setSaving(true);
    try {
      await settings.updateNotifications(prefs);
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
    } catch {
      setTestResult({ channel, success: false });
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
        <button onClick={handleSave} disabled={saving} className="btn-primary text-xs py-2 flex items-center gap-1.5">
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
            <div
              className="px-5 py-4 flex items-center justify-between cursor-pointer"
              onClick={() => setExpandedChannel(isExpanded ? null : channel.key)}
            >
              <div className="flex items-center gap-3">
                <div className="p-2 rounded-lg" style={{ background: isEnabled ? 'rgba(245, 158, 11, 0.08)' : 'rgba(42, 53, 72, 0.5)' }}>
                  <channel.icon className={cn('w-4 h-4', isEnabled ? 'text-horizon-400' : 'text-slate-500')} />
                </div>
                <div>
                  <p className="text-sm font-medium text-slate-200">{channel.label}</p>
                  <p className="text-xs text-slate-500">{channel.desc}</p>
                </div>
              </div>
              <div className="flex items-center gap-3">
                <Badge variant={isEnabled ? 'success' : 'info'}>
                  {isEnabled ? 'Active' : 'Inactive'}
                </Badge>
                {isExpanded ? <ChevronUp className="w-4 h-4 text-slate-500" /> : <ChevronDown className="w-4 h-4 text-slate-500" />}
              </div>
            </div>

            {isExpanded && (
              <CardContent className="pt-0 animate-slide-in-up">
                <div style={{ borderTop: '1px solid rgba(42, 53, 72, 0.4)' }} className="pt-4 space-y-4">
                  {/* Enable toggle */}
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-medium text-slate-300">Enable {channel.label}</span>
                    <ToggleSwitch
                      enabled={isEnabled}
                      onToggle={() => updateChannel(channel.key, 'enabled', !isEnabled)}
                    />
                  </div>

                  {/* Channel-specific fields */}
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    {channel.fields.map((field) => (
                      <div key={field.key}>
                        <label className="section-label mb-1.5 block">{field.label}</label>
                        <input
                          type={field.type}
                          value={String(channelPrefs[field.key] || '')}
                          onChange={(e) => updateChannel(channel.key, field.key, field.type === 'number' ? Number(e.target.value) : e.target.value)}
                          placeholder={field.placeholder}
                          className="input-field"
                        />
                      </div>
                    ))}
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
function SystemTab() {
  const [config, setConfig] = useState<SystemConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [localConfig, setLocalConfig] = useState<Partial<SystemConfig>>({});

  useEffect(() => {
    settings.getSystem().then(({ data }) => {
      setConfig(data);
      setLocalConfig({
        confidence_threshold: data.confidence_threshold,
        retention_days: data.retention_days,
        model_name: data.model_name,
        precision: data.precision,
        input_size: data.input_size,
      });
      setLoading(false);
    }).catch(() => setLoading(false));
  }, []);

  const handleSave = async () => {
    setSaving(true);
    try {
      await settings.updateSystem(localConfig);
      // Refresh
      const { data } = await settings.getSystem();
      setConfig(data);
    } finally {
      setSaving(false);
    }
  };

  const handleToggle = async (toggle: 'clip_saving' | 'detect_all') => {
    if (!config) return;
    const newVal = toggle === 'clip_saving' ? !config.clip_saving : !config.detect_all;
    if (toggle === 'clip_saving') {
      await settings.toggleClipSaving(newVal);
    } else {
      await settings.toggleDetectAll(newVal);
    }
    setConfig({ ...config, [toggle]: newVal });
  };

  if (loading || !config) {
    return <div className="glass-card p-8 text-center text-slate-500">Loading system configuration...</div>;
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-sm text-slate-400">AI inference and storage configuration</p>
        <button onClick={handleSave} disabled={saving} className="btn-primary text-xs py-2 flex items-center gap-1.5">
          {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <CheckCircle className="w-3.5 h-3.5" />}
          Save & Apply
        </button>
      </div>

      {/* Pipeline Toggles */}
      <Card variant="glass">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Sliders className="w-4 h-4 text-horizon-500" /> Pipeline Controls
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <ToggleItem
            title="Save Alert Clips"
            description="Record 30-second video clips when alerts fire"
            enabled={config.clip_saving}
            onToggle={() => handleToggle('clip_saving')}
          />
          <ToggleItem
            title="Detect All Objects"
            description="Alert on any person/vehicle even without zones configured"
            enabled={config.detect_all}
            onToggle={() => handleToggle('detect_all')}
          />
        </CardContent>
      </Card>

      {/* AI Configuration */}
      <Card variant="glass">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Cpu className="w-4 h-4 text-horizon-500" /> AI Inference
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <label className="section-label mb-1.5 block">Confidence Threshold</label>
              <div className="flex items-center gap-3">
                <input
                  type="range"
                  min={0.1}
                  max={0.95}
                  step={0.05}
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
              <label className="section-label mb-1.5 block">Model</label>
              <select
                value={localConfig.model_name ?? 'yolov8s'}
                onChange={(e) => setLocalConfig({ ...localConfig, model_name: e.target.value })}
                className="input-field"
              >
                <option value="yolov8n">YOLOv8n (Fastest, least accurate)</option>
                <option value="yolov8s">YOLOv8s (Balanced)</option>
                <option value="yolov8m">YOLOv8m (More accurate, slower)</option>
              </select>
            </div>
            <div>
              <label className="section-label mb-1.5 block">Precision</label>
              <select
                value={localConfig.precision ?? 'fp16'}
                onChange={(e) => setLocalConfig({ ...localConfig, precision: e.target.value })}
                className="input-field"
              >
                <option value="fp16">FP16 (Recommended for Jetson)</option>
                <option value="fp32">FP32 (Higher precision, slower)</option>
                <option value="int8">INT8 (Fastest, lower precision)</option>
              </select>
            </div>
            <div>
              <label className="section-label mb-1.5 block">Input Resolution</label>
              <select
                value={localConfig.input_size ?? 640}
                onChange={(e) => setLocalConfig({ ...localConfig, input_size: Number(e.target.value) })}
                className="input-field"
              >
                <option value={320}>320px (Fast)</option>
                <option value={480}>480px (Balanced)</option>
                <option value={640}>640px (Default)</option>
              </select>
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
              <label className="section-label mb-1.5 block">Clip Retention (Days)</label>
              <input
                type="number"
                min={1}
                max={365}
                value={localConfig.retention_days ?? 30}
                onChange={(e) => setLocalConfig({ ...localConfig, retention_days: Number(e.target.value) })}
                className="input-field"
              />
              <p className="text-xs text-slate-500 mt-1">Clips older than this are automatically deleted</p>
            </div>
            <div>
              <label className="section-label mb-1.5 block">Storage Quota</label>
              <div className="input-field flex items-center gap-2 cursor-not-allowed opacity-60">
                <Lock className="w-3.5 h-3.5 text-slate-500" />
                <span>{config.storage_quota_gb} GB</span>
              </div>
              <p className="text-xs text-slate-500 mt-1">Contact Horizon Services to change</p>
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
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    settings.getAccount().then(({ data }) => {
      setAccount(data);
      setLoading(false);
    }).catch(() => setLoading(false));
  }, []);

  if (loading || !account) {
    return <div className="glass-card p-8 text-center text-slate-500">Loading account information...</div>;
  }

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
            <p className="font-display font-semibold text-slate-200">Sentinel by Horizon v0.1.0</p>
            <p>NVIDIA Jetson Orin Nano 8GB</p>
            <p>Edge AI Surveillance & Business Analytics</p>
            <p className="pt-2 text-xs text-slate-600">A product of Horizon Services</p>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

// ============================================================================
// SHARED COMPONENTS
// ============================================================================

function ReadOnlyField({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <label className="section-label mb-1.5 block">{label}</label>
      <div className="input-field flex items-center gap-2 cursor-not-allowed opacity-60">
        <Lock className="w-3 h-3 text-slate-500 flex-shrink-0" />
        <span className="truncate">{value}</span>
      </div>
    </div>
  );
}

function ToggleItem({ title, description, enabled, onToggle }: {
  title: string; description: string; enabled: boolean; onToggle: () => void;
}) {
  return (
    <div className="flex items-center justify-between rounded-lg p-4"
         style={{ background: 'rgba(12, 17, 29, 0.3)', border: '1px solid rgba(42, 53, 72, 0.3)' }}>
      <div>
        <span className="text-sm font-medium text-slate-200">{title}</span>
        <p className="text-xs text-slate-500 mt-0.5">{description}</p>
      </div>
      <ToggleSwitch enabled={enabled} onToggle={onToggle} />
    </div>
  );
}

function ToggleSwitch({ enabled, onToggle }: { enabled: boolean; onToggle: () => void }) {
  return (
    <button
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
