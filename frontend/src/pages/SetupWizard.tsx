import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { useNavigate, useOutletContext } from 'react-router-dom';
import {
  Network, Usb, Monitor, Link2, Search, CheckCircle, AlertTriangle, Loader2, Download, ArrowLeft, Cpu,
} from 'lucide-react';
import { useToast } from '@/components/ToastContext';
import {
  cameraBridge, cameras as camerasApi, onboarding, SETUP_DISMISSED_EVENT, stream, systemApi,
  type BridgeStream, type DetectedDevice,
} from '@/lib/api';

type Connection = 'networked' | 'plugged';
type NetworkMethod = 'bridge' | 'url';
type Step = 'welcome' | 'connection' | 'add' | 'verify';

interface AddedCamera {
  id: number;
  name: string;
}

function errorText(err: unknown, fallback: string): string {
  const e = err as { response?: { data?: { detail?: unknown } }; message?: string };
  const detail = e.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail) && detail[0]?.msg) return String(detail[0].msg);
  return e.message || fallback;
}

function GpuStatus() {
  const [gpu, setGpu] = useState<{ ready: boolean; detail: string; action: string | null } | null>(null);
  useEffect(() => {
    systemApi.readiness()
      .then(({ data }) => {
        const check = data.checks.find((c: { key: string }) => c.key === 'gpu');
        if (check) setGpu(check);
      })
      .catch(() => setGpu(null));
  }, []);
  if (!gpu) return null;
  return (
    <div
      className={`rounded-lg border p-3 text-sm flex items-start gap-2 ${gpu.ready ? 'border-emerald-500/30 text-emerald-300' : 'border-amber-500/40 text-amber-300'}`}
      data-testid="wizard-gpu-status"
    >
      <Cpu className="w-4 h-4 mt-0.5 shrink-0" />
      <div>
        <p className="font-medium">{gpu.ready ? `AI runs on GPU: ${gpu.detail}` : 'No GPU available for AI yet'}</p>
        {!gpu.ready && (
          <p className="text-xs text-amber-200/80 mt-1">
            Sentinel only runs AI on an NVIDIA GPU, never on the CPU. You can add cameras now; detection starts when
            the GPU is ready. {gpu.action}
          </p>
        )}
      </div>
    </div>
  );
}

function CameraPreview({ camera }: { camera: AddedCamera }) {
  const [src, setSrc] = useState<string | null>(null);
  const srcRef = useRef<string | null>(null);
  const [status, setStatus] = useState<'waiting' | 'live' | 'error'>('waiting');

  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    let controller: AbortController | null = null;
    const poll = async () => {
      controller = new AbortController();
      try {
        const { data } = await stream.getTicket(camera.id, 'preview');
        if (!active) return;
        const url = `/api/stream/${camera.id}/preview?ticket=${encodeURIComponent(data.ticket)}`;
        const res = await fetch(url, { credentials: 'include', signal: controller.signal });
        if (!active) return;
        if (res.ok) {
          const blob = await res.blob();
          if (!active) return;
          const nextUrl = URL.createObjectURL(blob);
          if (srcRef.current) URL.revokeObjectURL(srcRef.current);
          srcRef.current = nextUrl;
          setSrc(nextUrl);
          setStatus('live');
        } else {
          setStatus((s) => (s === 'live' ? 'live' : 'waiting'));
        }
      } catch {
        if (active) setStatus((s) => (s === 'live' ? 'live' : 'waiting'));
      }
      if (active) timer = setTimeout(poll, 2000);
    };
    poll();
    return () => {
      active = false;
      clearTimeout(timer);
      controller?.abort();
      if (srcRef.current) {
        URL.revokeObjectURL(srcRef.current);
        srcRef.current = null;
      }
    };
  }, [camera.id]);

  return (
    <div className="rounded-lg border border-slate-700 p-3" data-testid="wizard-preview">
      <div className="flex items-center justify-between mb-2">
        <span className="text-sm font-medium text-slate-200">{camera.name}</span>
        {status === 'live'
          ? <span className="text-xs text-emerald-400 flex items-center gap-1"><CheckCircle className="w-3 h-3" /> Receiving video</span>
          : <span className="text-xs text-slate-400 flex items-center gap-1"><Loader2 className="w-3 h-3 animate-spin" /> Waiting for video…</span>}
      </div>
      <div className="aspect-video bg-slate-900 rounded flex items-center justify-center overflow-hidden">
        {src
          ? <img src={src} alt={`Live preview from ${camera.name}`} className="w-full h-full object-contain" />
          : <Monitor className="w-8 h-8 text-slate-600" aria-hidden="true" />}
      </div>
    </div>
  );
}

export default function SetupWizard() {
  const navigate = useNavigate();
  const outletContext = useOutletContext<{ clearNeedsSetup?: () => void } | null>();
  const { addToast } = useToast();
  const [step, setStep] = useState<Step>('welcome');
  const [connection, setConnection] = useState<Connection | null>(null);
  const [method, setMethod] = useState<NetworkMethod>('bridge');
  const [added, setAdded] = useState<AddedCamera[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Bridge
  const [creds, setCreds] = useState({ host: '', username: 'sentinel', password: '' });
  const [streams, setStreams] = useState<BridgeStream[] | null>(null);
  const [chosen, setChosen] = useState<Record<string, string>>({});
  // Stream URL
  const [manual, setManual] = useState({ name: '', url: '' });
  // Plugged in
  const [devices, setDevices] = useState<DetectedDevice[] | null>(null);
  const [deviceNames, setDeviceNames] = useState<Record<string, string>>({});

  const scanDevices = useCallback(async () => {
    setBusy(true);
    setError(null);
    try {
      const { data } = await camerasApi.detect();
      setDevices(data);
      setDeviceNames(Object.fromEntries(data.filter((d) => !d.in_use).map((d, i) => [d.path, d.name || `Camera ${i + 1}`])));
    } catch (err) {
      setError(errorText(err, 'Could not scan for cameras'));
    } finally {
      setBusy(false);
    }
  }, []);

  const discover = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const { data } = await cameraBridge.discover(creds);
      setStreams(data.streams);
      setChosen(Object.fromEntries(data.streams.map((s, i) => [s.path, `Camera ${i + 1}`])));
      if (data.streams.length === 0) setError('The bridge is running but is not sharing any cameras.');
    } catch (err) {
      setError(errorText(err, 'Could not reach the camera bridge'));
    } finally {
      setBusy(false);
    }
  };

  const addBridgeCameras = async () => {
    const selection = Object.entries(chosen).filter(([, name]) => name.trim()).map(([path, name]) => ({ path, name: name.trim() }));
    if (!selection.length) return;
    setBusy(true);
    setError(null);
    try {
      const { data } = await cameraBridge.add(creds, selection);
      setAdded(data.created.map((c) => ({ id: c.id, name: c.name })));
      setStep('verify');
    } catch (err) {
      setError(errorText(err, 'Could not add the cameras'));
    } finally {
      setBusy(false);
    }
  };

  const addManual = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const { data } = await camerasApi.create({ name: manual.name.trim(), source_type: 'rtsp', source_uri: manual.url.trim() });
      setAdded([{ id: data.id, name: data.name }]);
      setStep('verify');
    } catch (err) {
      setError(errorText(err, 'Could not add the camera'));
    } finally {
      setBusy(false);
    }
  };

  const addDevices = async () => {
    const selection = Object.entries(deviceNames).filter(([, name]) => name.trim());
    if (!selection.length || !devices) return;
    setBusy(true);
    setError(null);
    const created: AddedCamera[] = [];
    try {
      for (const [path, name] of selection) {
        const device = devices.find((d) => d.path === path);
        const { data } = await camerasApi.create({
          name: name.trim(),
          source_type: device?.source_type || 'usb',
          source_uri: path,
          resolution: device?.resolution,
          fps: device?.fps,
        });
        created.push({ id: data.id, name: data.name });
      }
      setAdded(created);
      setStep('verify');
    } catch (err) {
      setAdded(created);
      setError(errorText(err, 'Could not add every camera'));
    } finally {
      setBusy(false);
    }
  };

  const dismissSetupGuard = () => {
    sessionStorage.setItem('sentinel-setup-dismissed', '1');
    outletContext?.clearNeedsSetup?.();
    window.dispatchEvent(new Event(SETUP_DISMISSED_EVENT));
  };

  const finish = async () => {
    try {
      await onboarding.complete();
    } catch {
      // Admins may not complete the tenant wizard; the cameras are saved either way.
    }
    dismissSetupGuard();
    addToast('Setup complete', 'success');
    navigate('/live');
  };

  const skip = () => {
    dismissSetupGuard();
    navigate('/');
  };

  return (
    <div className="max-w-3xl mx-auto py-8 space-y-6" data-testid="setup-wizard">
      <div>
        <h1 className="text-2xl font-semibold text-slate-100">Welcome to Sentinel</h1>
        <p className="text-sm text-slate-400 mt-1">Let&apos;s connect your cameras. This takes a couple of minutes.</p>
      </div>

      {error && (
        <div role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-300 flex gap-2">
          <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" /> {error}
        </div>
      )}

      {step === 'welcome' && (
        <div className="glass-card p-6 space-y-4">
          <GpuStatus />
          <p className="text-sm text-slate-300">
            You&apos;ll choose how your cameras connect, add them, and confirm Sentinel is receiving video.
          </p>
          <div className="flex gap-3">
            <button type="button" className="btn-primary" onClick={() => setStep('connection')}>Get started</button>
            <button type="button" className="btn-secondary" onClick={skip}>Set up later</button>
          </div>
        </div>
      )}

      {step === 'connection' && (
        <div className="space-y-4">
          <h2 className="text-lg font-medium text-slate-200">How are your cameras connected?</h2>
          <div className="grid md:grid-cols-2 gap-4">
            <button
              type="button"
              className={`glass-card p-5 text-left hover:border-horizon-500 border ${connection === 'networked' ? 'border-horizon-500' : 'border-transparent'}`}
              onClick={() => { setConnection('networked'); setStep('add'); }}
            >
              <Network className="w-6 h-6 text-horizon-400 mb-2" />
              <p className="font-medium text-slate-100">Networked</p>
              <p className="text-xs text-slate-400 mt-1">
                IP cameras on your network, or cameras plugged into another computer that shares them with Sentinel.
              </p>
            </button>
            <button
              type="button"
              className={`glass-card p-5 text-left hover:border-horizon-500 border ${connection === 'plugged' ? 'border-horizon-500' : 'border-transparent'}`}
              onClick={() => { setConnection('plugged'); setStep('add'); if (devices === null) void scanDevices(); }}
            >
              <Usb className="w-6 h-6 text-horizon-400 mb-2" />
              <p className="font-medium text-slate-100">Plugged into this Sentinel device</p>
              <p className="text-xs text-slate-400 mt-1">USB or CSI cameras connected directly to the machine running Sentinel.</p>
            </button>
          </div>
          <button type="button" className="text-xs text-slate-400 flex items-center gap-1" onClick={() => setStep('welcome')}>
            <ArrowLeft className="w-3 h-3" /> Back
          </button>
        </div>
      )}

      {step === 'add' && connection === 'networked' && (
        <div className="space-y-4">
          <div className="flex gap-2" role="tablist">
            <button type="button" role="tab" aria-selected={method === 'bridge'} className={method === 'bridge' ? 'btn-primary text-xs' : 'btn-secondary text-xs'} onClick={() => setMethod('bridge')}>
              Cameras on another computer
            </button>
            <button type="button" role="tab" aria-selected={method === 'url'} className={method === 'url' ? 'btn-primary text-xs' : 'btn-secondary text-xs'} onClick={() => setMethod('url')}>
              IP camera stream address
            </button>
          </div>

          {method === 'bridge' && (
            <div className="glass-card p-5 space-y-4">
              <div className="text-sm text-slate-300 space-y-2">
                <p className="font-medium text-slate-100">1. On the computer the cameras are plugged into, run the Sentinel Camera Bridge</p>
                <a className="btn-secondary text-xs inline-flex items-center gap-1" href={cameraBridge.scriptUrl}>
                  <Download className="w-3 h-3" /> Download camera_bridge.py
                </a>
                <pre className="bg-slate-900 rounded p-2 text-xs text-slate-300 overflow-x-auto">python3 camera_bridge.py run</pre>
                <p className="text-xs text-slate-400">It prints the address and password to enter below. Requires ffmpeg on that computer.</p>
              </div>
              <form className="space-y-3" onSubmit={discover}>
                <p className="font-medium text-sm text-slate-100">2. Enter what the bridge printed</p>
                <div className="grid md:grid-cols-3 gap-3">
                  <label className="text-xs text-slate-400">Address
                    <input className="input-field mt-1" required value={creds.host} placeholder="192.168.0.99"
                      onChange={(e) => setCreds({ ...creds, host: e.target.value })} />
                  </label>
                  <label className="text-xs text-slate-400">Username
                    <input className="input-field mt-1" required value={creds.username}
                      onChange={(e) => setCreds({ ...creds, username: e.target.value })} />
                  </label>
                  <label className="text-xs text-slate-400">Password
                    <input className="input-field mt-1" type="password" required value={creds.password}
                      onChange={(e) => setCreds({ ...creds, password: e.target.value })} />
                  </label>
                </div>
                <button type="submit" className="btn-primary text-xs inline-flex items-center gap-1" disabled={busy}>
                  {busy ? <Loader2 className="w-3 h-3 animate-spin" /> : <Search className="w-3 h-3" />} Find cameras
                </button>
              </form>
              {streams && streams.length > 0 && (
                <div className="space-y-2">
                  <p className="font-medium text-sm text-slate-100">3. Name the cameras to add</p>
                  {streams.map((s) => (
                    <div key={s.path} className="flex items-center gap-3" data-testid="bridge-stream">
                      <input
                        type="checkbox"
                        aria-label={`Add ${s.path}`}
                        checked={s.path in chosen}
                        onChange={(e) => setChosen((c) => {
                          const next = { ...c };
                          if (e.target.checked) next[s.path] = `Camera ${Object.keys(c).length + 1}`;
                          else delete next[s.path];
                          return next;
                        })}
                      />
                      <span className="text-xs text-slate-400 w-14">{s.path}</span>
                      <span className={`text-xs w-20 ${s.ready ? 'text-emerald-400' : 'text-amber-400'}`}>{s.ready ? 'streaming' : 'starting'}</span>
                      {s.path in chosen && (
                        <input className="input-field flex-1" aria-label={`Name for ${s.path}`} value={chosen[s.path]}
                          onChange={(e) => setChosen((c) => ({ ...c, [s.path]: e.target.value }))} />
                      )}
                    </div>
                  ))}
                  <button type="button" className="btn-primary text-xs" disabled={busy || !Object.keys(chosen).length} onClick={addBridgeCameras}>
                    Add {Object.keys(chosen).length} camera{Object.keys(chosen).length === 1 ? '' : 's'}
                  </button>
                </div>
              )}
            </div>
          )}

          {method === 'url' && (
            <form className="glass-card p-5 space-y-3" onSubmit={addManual}>
              <p className="text-sm text-slate-300">Enter the camera&apos;s RTSP address from its manual or app, including the username and password if it has one.</p>
              <label className="text-xs text-slate-400 block">Camera name
                <input className="input-field mt-1" required value={manual.name} onChange={(e) => setManual({ ...manual, name: e.target.value })} />
              </label>
              <label className="text-xs text-slate-400 block">Stream address
                <input className="input-field mt-1" required placeholder="rtsp://user:password@192.168.0.50:554/stream1"
                  value={manual.url} onChange={(e) => setManual({ ...manual, url: e.target.value })} />
              </label>
              <button type="submit" className="btn-primary text-xs inline-flex items-center gap-1" disabled={busy}>
                <Link2 className="w-3 h-3" /> Add camera
              </button>
            </form>
          )}
          <button type="button" className="text-xs text-slate-400 flex items-center gap-1" onClick={() => setStep('connection')}>
            <ArrowLeft className="w-3 h-3" /> Back
          </button>
        </div>
      )}

      {step === 'add' && connection === 'plugged' && (
        <div className="glass-card p-5 space-y-3">
          <div className="flex items-center justify-between">
            <p className="font-medium text-slate-100">Cameras connected to this device</p>
            <button type="button" className="btn-secondary text-xs" onClick={scanDevices} disabled={busy}>Scan again</button>
          </div>
          {busy && <p className="text-sm text-slate-400 flex items-center gap-2"><Loader2 className="w-4 h-4 animate-spin" /> Scanning…</p>}
          {!busy && (!devices || devices.length === 0) && (
            <div className="space-y-2">
              <p className="text-sm text-slate-400">
                No cameras found. Check the cable, then scan again. If the cameras are plugged into another computer, share them over the network with Camera Bridge.
              </p>
              <button
                type="button"
                className="btn-secondary text-xs"
                onClick={() => {
                  setConnection('networked');
                  setMethod('bridge');
                  setError(null);
                }}
              >
                Use Camera Bridge instead
              </button>
            </div>
          )}
          {devices?.map((d) => (
            <div key={d.path} className="flex items-center gap-3" data-testid="local-device">
              <input type="checkbox" aria-label={`Add ${d.name}`} disabled={d.in_use} checked={d.path in deviceNames}
                onChange={(e) => setDeviceNames((n) => {
                  const next = { ...n };
                  if (e.target.checked) next[d.path] = d.name;
                  else delete next[d.path];
                  return next;
                })} />
              <span className="text-xs text-slate-400 w-40 truncate">{d.name} · {d.resolution}</span>
              {d.in_use
                ? <span className="text-xs text-slate-500">already added</span>
                : d.path in deviceNames && (
                  <input className="input-field flex-1" aria-label={`Name for ${d.name}`} value={deviceNames[d.path]}
                    onChange={(e) => setDeviceNames((n) => ({ ...n, [d.path]: e.target.value }))} />
                )}
            </div>
          ))}
          {devices && devices.length > 0 && (
            <button type="button" className="btn-primary text-xs" disabled={busy || !Object.keys(deviceNames).length} onClick={addDevices}>
              Add selected cameras
            </button>
          )}
          <button type="button" className="text-xs text-slate-400 flex items-center gap-1" onClick={() => setStep('connection')}>
            <ArrowLeft className="w-3 h-3" /> Back
          </button>
        </div>
      )}

      {step === 'verify' && (
        <div className="space-y-4">
          <h2 className="text-lg font-medium text-slate-200">Checking the video</h2>
          <p className="text-sm text-slate-400">Live pictures appear below once Sentinel is receiving video. This can take up to 30 seconds.</p>
          <div className="grid md:grid-cols-2 gap-4">
            {added.map((camera) => <CameraPreview key={camera.id} camera={camera} />)}
          </div>
          <div className="flex gap-3">
            <button type="button" className="btn-primary" onClick={finish}>Finish setup</button>
            <button type="button" className="btn-secondary" onClick={() => { setStep('connection'); setStreams(null); }}>Add more cameras</button>
          </div>
        </div>
      )}
    </div>
  );
}
