import { useCallback, useEffect, useState } from 'react';
import { Video, Maximize2, X, AlertTriangle, Layers, Terminal } from 'lucide-react';
import { Link, useSearchParams } from 'react-router-dom';
import { cn } from '@/lib/utils';
import { Badge, StatusDot } from '@/components/ui/Badge';
import { CameraFeedSkeleton } from '@/components/ui/Skeleton';
import {
  cameras as camerasApi, gpuRuntime, profiles as profilesApi, provenance as provenanceApi, zones as zonesApi,
  type Camera, type CameraProfile, type Zone,
} from '@/lib/api';
import InferenceTracePanel from '@/components/InferenceTracePanel';
import AIVisionPlayer from '@/components/live/AIVisionPlayer';
import LiveLinkProvider from '@/components/live/LiveLinkProvider';
import type { HudGpuTelemetry, HudToggles } from '@/components/live/LiveHUD';
import type { ProvenanceSealInfo } from '@/components/live/ProvenanceSealBadge';
import { useLivePreferences } from '@/hooks/useLivePreferences';
import { useReducedMotion } from '@/hooks/useReducedMotion';
import { useStreamConfig } from '@/hooks/useStreamConfig';
import type { ConnectionStatus } from '@/lib/live/liveConnection';
import type { LiveModeName } from '@/lib/live/protocol';

interface CameraProfileData {
  profiles: CameraProfile[];
  activeProfile: CameraProfile | null;
  zones: Zone[];
}

const TOGGLES_KEY = 'sentinel-live-toggles';
const DEFAULT_TOGGLES: HudToggles = { boxes: true, trails: true, faces: true, patterns: true, zones: false, hud: true };

function loadToggles(): HudToggles {
  try {
    const stored = JSON.parse(localStorage.getItem(TOGGLES_KEY) ?? 'null') as Partial<HudToggles> | null;
    return { ...DEFAULT_TOGGLES, ...(stored ?? {}) };
  } catch {
    return DEFAULT_TOGGLES;
  }
}

export default function LiveView() {
  const [searchParams] = useSearchParams();
  const [cameraList, setCameraList] = useState<Camera[]>([]);
  const [expandedCamera, setExpandedCamera] = useState<number | null>(() => {
    const raw = searchParams.get('camera_id');
    const parsed = raw ? Number(raw) : NaN;
    return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
  });
  const [streamStatus, setStreamStatus] = useState<Record<number, ConnectionStatus>>({});
  const [loading, setLoading] = useState(true);
  const [profileData, setProfileData] = useState<Record<number, CameraProfileData>>({});
  const [toggles, setToggles] = useState<HudToggles>(loadToggles);
  const [showTrace, setShowTrace] = useState(() => {
    try {
      return localStorage.getItem('sentinel-show-trace') !== '0';
    } catch {
      return true;
    }
  });
  const [error, setError] = useState<string | null>(null);
  const prefs = useLivePreferences();
  const reducedMotion = useReducedMotion();
  const streamConfig = useStreamConfig();
  const mode: LiveModeName = prefs.mode;
  const shownMode: LiveModeName = reducedMotion ? 'guard' : mode;
  const [provenanceSeal, setProvenanceSeal] = useState<ProvenanceSealInfo | null>(null);
  const [gpuTelemetryByCam, setGpuTelemetryByCam] = useState<{
    vramMb?: number;
    gpuTempC?: number;
    voiActions: Record<string, string>;
  } | null>(null);

  useEffect(() => {
    let active = true;
    provenanceApi.epochs()
      .then(({ data }) => {
        if (!active) return;
        setProvenanceSeal({
          epochId: data.current_epoch_id,
          verified: data.epochs.length > 0 || data.current_epoch_id >= 0,
          backendType: data.backend_type,
          tpmPresent: Boolean(data.tpm_2_0_present),
          lossless: false,
        });
      })
      .catch(() => {
        if (active) setProvenanceSeal(null);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (shownMode !== 'analyst') return;
    let active = true;
    const pollGpu = () => {
      Promise.all([
        gpuRuntime.nvml().catch(() => null),
        gpuRuntime.voiSchedule().catch(() => null),
        gpuRuntime.ledger().catch(() => null),
      ]).then(([nvmlRes, voiRes, ledgerRes]) => {
        if (!active) return;
        const nvml = nvmlRes?.data;
        const voi = voiRes?.data;
        const ledger = ledgerRes?.data;
        const vramMb =
          typeof nvml?.vram_used_mb === 'number'
            ? nvml.vram_used_mb
            : typeof ledger?.total_allocated_mb === 'number'
              ? ledger.total_allocated_mb
              : undefined;
        const gpuTempC = typeof nvml?.temp_c === 'number' ? nvml.temp_c : undefined;
        const voiActions = voi?.action_names ?? {};
        setGpuTelemetryByCam({ vramMb, gpuTempC, voiActions });
      });
    };
    pollGpu();
    const timer = window.setInterval(pollGpu, 5000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [shownMode]);

  const gpuTelemetryFor = useCallback(
    (camId: number): HudGpuTelemetry | undefined => {
      if (shownMode !== 'analyst' || !gpuTelemetryByCam) return undefined;
      return {
        vramMb: gpuTelemetryByCam.vramMb,
        gpuTempC: gpuTelemetryByCam.gpuTempC,
        voiTier: gpuTelemetryByCam.voiActions[String(camId)],
      };
    },
    [shownMode, gpuTelemetryByCam],
  );

  useEffect(() => {
    try {
      localStorage.setItem('sentinel-show-trace', showTrace ? '1' : '0');
    } catch {
      // Ignore storage quota/privacy-mode errors.
    }
  }, [showTrace]);
  useEffect(() => {
    try {
      localStorage.setItem(TOGGLES_KEY, JSON.stringify(toggles));
    } catch {
      // Ignore storage quota/privacy-mode errors.
    }
  }, [toggles]);

  const onToggle = useCallback((key: keyof HudToggles) => {
    setToggles((current) => ({ ...current, [key]: !current[key] }));
  }, []);
  const statusSetter = useCallback(
    (cameraId: number) => (status: ConnectionStatus) =>
      setStreamStatus((prev) => (prev[cameraId] === status ? prev : { ...prev, [cameraId]: status })),
    [],
  );
  const isLive = (cameraId: number) => streamStatus[cameraId] === 'live';

  const fetchProfileData = useCallback(async (cameras: Camera[]) => {
    const results: Record<number, CameraProfileData> = {};
    const profileResults = await Promise.all(
      cameras.map((cam) => profilesApi.list(cam.id).then(({ data }) => ({ camId: cam.id, profiles: data })).catch(() => ({ camId: cam.id, profiles: [] as CameraProfile[] })))
    );
    const activeProfiles: { camId: number; profile: CameraProfile }[] = [];
    for (const { camId, profiles: profs } of profileResults) {
      const active = profs.find((p) => p.is_active) ?? null;
      results[camId] = { profiles: profs, activeProfile: active, zones: [] };
      if (active) activeProfiles.push({ camId, profile: active });
    }
    const zoneResults = await Promise.all(
      activeProfiles.map(({ camId, profile }) =>
        zonesApi.list({ profile_id: profile.id }).then(({ data }) => ({ camId, zones: data })).catch(() => ({ camId, zones: [] as Zone[] }))
      )
    );
    for (const { camId, zones: z } of zoneResults) {
      results[camId].zones = z;
    }
    setProfileData(results);
  }, []);

  useEffect(() => {
    camerasApi
      .list()
      .then(({ data }) => {
        setCameraList(data);
        setError(null);
        setLoading(false);
        void fetchProfileData(data);
      })
      .catch(() => {
        setError('Could not load cameras. Refresh to try again.');
        setLoading(false);
      });
  }, [fetchProfileData]);

  const handleExpand = (camId: number) => {
    setExpandedCamera(expandedCamera === camId ? null : camId);
  };

  if (loading) {
    return (
      <div className="space-y-6 animate-fade-in">
        <h1 className="text-2xl font-bold text-white">Live View</h1>
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {[...Array(4)].map((_, i) => <CameraFeedSkeleton key={i} />)}
        </div>
      </div>
    );
  }

  const handleProfileSwitch = async (camId: number, profileId: number) => {
    setError(null);
    try {
      await profilesApi.activate(profileId);
      const { data: profs } = await profilesApi.list(camId);
      const active = profs.find((p) => p.is_active) ?? null;
      let camZones: Zone[] = [];
      if (active) {
        const { data: z } = await zonesApi.list({ profile_id: active.id });
        camZones = z;
      }
      setProfileData((prev) => ({
        ...prev,
        [camId]: { profiles: profs, activeProfile: active, zones: camZones },
      }));
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(detail || 'Failed to switch detection profile.');
    }
  };

  const zonesButton = (size: 'sm' | 'md') => (
    <button
      onClick={() => onToggle('zones')}
      className={cn(
        'flex items-center gap-1.5 rounded-lg font-medium transition-all',
        size === 'sm' ? 'px-2.5 py-1.5 text-xs' : 'px-3 py-2 text-sm',
        toggles.zones
          ? 'bg-horizon-600/15 text-horizon-400 border border-horizon-500/20'
          : 'btn-ghost'
      )}
      aria-pressed={toggles.zones}
      title={toggles.zones ? 'Hide zone overlay' : 'Show zone overlay'}
    >
      <Layers className={size === 'sm' ? 'w-3.5 h-3.5' : 'w-4 h-4'} />
      Zones
    </button>
  );

  // Full-screen expanded view
  if (expandedCamera !== null) {
    const cam = cameraList.find(c => c.id === expandedCamera);
    if (!cam) {
      return (
        <div className="space-y-4 animate-fade-in">
          <div className="glass-card p-12 text-center space-y-3">
            <Video className="w-10 h-10 text-slate-500 mx-auto" aria-hidden="true" />
            <h1 className="text-xl font-bold text-white">Camera not found</h1>
            <p className="text-sm text-slate-400">
              Camera #{expandedCamera} is not configured or has been removed.
            </p>
            <button
              type="button"
              onClick={() => setExpandedCamera(null)}
              className="btn-primary text-xs"
            >
              Back to all cameras
            </button>
          </div>
        </div>
      );
    }
    const camData = profileData[cam.id];
    const expandedActiveProfile = camData?.activeProfile ?? null;
    const expandedZones = camData?.zones ?? [];
    const expandedProfiles = camData?.profiles ?? [];

    return (
      <LiveLinkProvider mode={shownMode} reducedMotion={reducedMotion}>
        <div className="space-y-4 animate-fade-in">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-3">
              <button
                onClick={() => setExpandedCamera(null)}
                className="btn-ghost p-2"
                aria-label="Back to all cameras"
              >
                <X className="w-5 h-5" />
              </button>
              <div>
                <h1 className="text-xl font-bold text-white flex items-center gap-2">
                  <StatusDot status={isLive(cam.id) ? 'online' : 'offline'} />
                  {cam.name}
                </h1>
                <p className="text-xs text-slate-400">{cam.resolution} @ {cam.fps}fps | {cam.source_type}</p>
              </div>
            </div>
            <div className="flex items-center gap-3">
              {expandedProfiles.length > 0 && (
                <select
                  value={expandedActiveProfile?.id ?? ''}
                  onChange={(e) => {
                    const id = Number(e.target.value);
                    if (id) handleProfileSwitch(cam.id, id);
                  }}
                  className="input-field text-xs py-1.5 px-2 w-auto"
                  aria-label="Active detection profile"
                >
                  <option value="" disabled>Select profile</option>
                  {expandedProfiles.map((p) => (
                    <option key={p.id} value={p.id}>{p.name}{p.is_active ? ' (active)' : ''}</option>
                  ))}
                </select>
              )}
              {expandedZones.length > 0 && zonesButton('sm')}
              <button
                onClick={() => setShowTrace((v) => !v)}
                className={cn(
                  'flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium transition-all',
                  showTrace
                    ? 'bg-emerald-600/15 text-emerald-400 border border-emerald-500/20'
                    : 'btn-ghost'
                )}
                aria-pressed={showTrace}
                title={showTrace ? 'Hide model trace' : 'Show model trace'}
              >
                <Terminal className="w-3.5 h-3.5" />
                Model trace
              </button>
              <Badge variant={isLive(cam.id) ? 'live' : 'offline'}>
                {isLive(cam.id) ? 'Live' : 'Offline'}
              </Badge>
            </div>
          </div>

          {error && (
            <div role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-300 flex items-center gap-2">
              <AlertTriangle className="w-4 h-4 shrink-0" aria-hidden="true" />
              <span>{error}</span>
            </div>
          )}

          {expandedProfiles.length === 0 && (
            <UnconfiguredBanner cameraId={cam.id} />
          )}

          <div className={cn('grid gap-4', showTrace && 'lg:grid-cols-[minmax(0,1fr)_380px]')}>
            <div className="glass-card overflow-hidden self-start">
              <AIVisionPlayer
                key={cam.id}
                cameraId={cam.id}
                cameraName={cam.name}
                zones={expandedZones}
                mode={mode}
                allowedModes={prefs.allowed_modes}
                onModeChange={(next) => void prefs.setMode(next)}
                toggles={toggles}
                onToggle={onToggle}
                reducedMotion={reducedMotion}
                onStatusChange={statusSetter(cam.id)}
                provenance={provenanceSeal}
                gpuTelemetry={gpuTelemetryFor(cam.id)}
                whepEnabled={streamConfig.whep_enabled}
                whepIceServers={streamConfig.whep_ice_servers}
                whepPath={streamConfig.whep_path}
              />
            </div>
            {showTrace && (
              <InferenceTracePanel key={cam.id} cameraId={cam.id} className="h-[420px] lg:h-auto lg:max-h-[calc(100vh-12rem)] lg:min-h-[360px]" />
            )}
          </div>

          {/* Camera selector strip */}
          <div className="flex gap-2 overflow-x-auto pb-2">
            {cameraList.map((c) => (
              <button
                key={c.id}
                onClick={() => setExpandedCamera(c.id)}
                className={cn(
                  'flex items-center gap-2 px-3 py-2 rounded-lg text-sm font-medium transition-all whitespace-nowrap',
                  expandedCamera === c.id
                    ? 'bg-horizon-600/15 text-horizon-400 border border-horizon-500/20'
                    : 'btn-ghost'
                )}
              >
                <StatusDot status={c.id === cam.id && isLive(c.id) ? 'online' : 'offline'} />
                {c.name}
              </button>
            ))}
          </div>
        </div>
      </LiveLinkProvider>
    );
  }

  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white">Live View</h1>
          <p className="text-sm text-slate-400 mt-1">
            {cameraList.length} camera{cameraList.length !== 1 ? 's' : ''} configured
          </p>
        </div>
        {zonesButton('md')}
      </div>

      {error && (
        <div role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-300 flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      {cameraList.length === 0 ? (
        <div className="glass-card p-16 text-center">
          <Video className="w-12 h-12 text-slate-600 mx-auto mb-3" />
          <p className="text-slate-400 font-medium text-lg">No cameras configured</p>
          <p className="text-slate-500 text-sm mt-2">Add cameras in Settings to start live viewing</p>
        </div>
      ) : (
        <div className={cn(
          'grid gap-4',
          cameraList.length === 1 && 'grid-cols-1',
          cameraList.length === 2 && 'grid-cols-1 lg:grid-cols-2',
          cameraList.length >= 3 && 'grid-cols-1 md:grid-cols-2',
          cameraList.length >= 5 && 'grid-cols-1 md:grid-cols-2 xl:grid-cols-3',
        )}>
          {cameraList.map((cam) => {
            const camData = profileData[cam.id];
            const activeProf = camData?.activeProfile ?? null;
            const camZones = camData?.zones ?? [];
            const camProfiles = camData?.profiles ?? [];

            return (
              <div
                key={cam.id}
                className="glass-card-hover overflow-hidden group"
              >
                <div className="relative">
                  <AIVisionPlayer
                    cameraId={cam.id}
                    cameraName={cam.name}
                    zones={camZones}
                    mode={mode}
                    allowedModes={prefs.allowed_modes}
                    toggles={toggles}
                    onToggle={onToggle}
                    reducedMotion={reducedMotion}
                    compact
                    onStatusChange={statusSetter(cam.id)}
                    provenance={provenanceSeal}
                    gpuTelemetry={gpuTelemetryFor(cam.id)}
                    whepEnabled={streamConfig.whep_enabled}
                    whepIceServers={streamConfig.whep_ice_servers}
                    whepPath={streamConfig.whep_path}
                  />
                  {activeProf && (
                    <span className="absolute bottom-3 left-3 bg-blue-600 text-white text-xs px-2 py-0.5 rounded-full">
                      {activeProf.name}
                    </span>
                  )}
                  <button
                    type="button"
                    onClick={() => handleExpand(cam.id)}
                    className="absolute top-3 right-3 z-20 p-1.5 rounded-lg bg-black/50 backdrop-blur-sm text-white
                               opacity-100 md:opacity-0 md:group-hover:opacity-100 focus-visible:opacity-100 focus:opacity-100 transition-opacity hover:bg-black/70"
                    aria-label={`Expand ${cam.name}`}
                  >
                    <Maximize2 className="w-4 h-4" />
                  </button>
                </div>
                {camProfiles.length === 0 && (
                  <UnconfiguredBanner cameraId={cam.id} />
                )}
                <div className="px-4 py-3 flex items-center justify-between">
                  <div className="flex items-center gap-2 min-w-0">
                    <StatusDot status={isLive(cam.id) ? 'online' : 'offline'} />
                    <div className="min-w-0">
                      <span className="text-sm font-medium text-slate-200 block truncate">{cam.name}</span>
                      <span className="text-xs text-slate-500">{cam.resolution} @ {cam.fps}fps</span>
                    </div>
                  </div>
                  <Badge variant={isLive(cam.id) ? 'live' : 'offline'}>
                    {isLive(cam.id) ? 'Live' : 'Offline'}
                  </Badge>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

// ── Unconfigured camera banner ──────────────────────────────────────────────

function UnconfiguredBanner({ cameraId }: { cameraId: number }) {
  return (
    <div className="mx-4 mt-2 rounded-lg px-3 py-2 flex items-center gap-2 bg-amber-500/10 border border-amber-500/30 text-amber-400">
      <AlertTriangle className="w-4 h-4 flex-shrink-0" />
      <span className="text-xs">No detection zones configured — alerts are inactive.</span>
      <Link
        to={`/cameras/${cameraId}/setup`}
        className="text-xs font-medium ml-auto whitespace-nowrap hover:underline"
      >
        Set up now &rarr;
      </Link>
    </div>
  );
}
