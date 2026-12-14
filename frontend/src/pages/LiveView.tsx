import { useEffect, useState, useRef, useCallback } from 'react';
import { Video, Maximize2, X, AlertTriangle, Layers, Terminal } from 'lucide-react';
import { Link } from 'react-router-dom';
import { cn } from '@/lib/utils';
import { Badge, StatusDot } from '@/components/ui/Badge';
import { CameraFeedSkeleton } from '@/components/ui/Skeleton';
import {
  cameras as camerasApi, profiles as profilesApi, zones as zonesApi,
  type Camera, type CameraProfile, type Zone,
} from '@/lib/api';
import { useStreamTicket, getStreamUrl } from '@/hooks/useStreamTicket';
import ZoneOverlay from '@/components/ZoneOverlay';
import WebRTCPlayer from '@/components/WebRTCPlayer';
import InferenceTracePanel from '@/components/InferenceTracePanel';

interface CameraProfileData {
  profiles: CameraProfile[];
  activeProfile: CameraProfile | null;
  zones: Zone[];
}

export default function LiveView() {
  const [cameraList, setCameraList] = useState<Camera[]>([]);
  const [expandedCamera, setExpandedCamera] = useState<number | null>(null);
  const [streamErrors, setStreamErrors] = useState<Record<number, boolean>>({});
  const [loading, setLoading] = useState(true);
  const [profileData, setProfileData] = useState<Record<number, CameraProfileData>>({});
  const [showZones, setShowZones] = useState(false);
  const [showTrace, setShowTrace] = useState(
    () => localStorage.getItem('sentinel-show-trace') !== '0',
  );
  useEffect(() => {
    localStorage.setItem('sentinel-show-trace', showTrace ? '1' : '0');
  }, [showTrace]);

  const fetchProfileData = useCallback(async (cameras: Camera[]) => {
    const results: Record<number, CameraProfileData> = {};
    // Batch-fetch profiles for all cameras
    const profileResults = await Promise.all(
      cameras.map((cam) => profilesApi.list(cam.id).then(({ data }) => ({ camId: cam.id, profiles: data })).catch(() => ({ camId: cam.id, profiles: [] as CameraProfile[] })))
    );
    // Build map and find active profiles
    const activeProfiles: { camId: number; profile: CameraProfile }[] = [];
    for (const { camId, profiles: profs } of profileResults) {
      const active = profs.find((p) => p.is_active) ?? null;
      results[camId] = { profiles: profs, activeProfile: active, zones: [] };
      if (active) activeProfiles.push({ camId, profile: active });
    }
    // Batch-fetch zones for cameras with active profiles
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
    camerasApi.list().then(({ data }) => {
      setCameraList(data);
      setLoading(false);
      fetchProfileData(data);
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
    await profilesApi.activate(profileId);
    // Refresh profile data for this camera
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
  };

  // Full-screen expanded view
  if (expandedCamera !== null) {
    const cam = cameraList.find(c => c.id === expandedCamera);
    if (!cam) return null;
    const camData = profileData[cam.id];
    const expandedActiveProfile = camData?.activeProfile ?? null;
    const expandedZones = camData?.zones ?? [];
    const expandedProfiles = camData?.profiles ?? [];

    return (
      <div className="space-y-4 animate-fade-in">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-3">
            <button
              onClick={() => setExpandedCamera(null)}
              className="btn-ghost p-2"
            >
              <X className="w-5 h-5" />
            </button>
            <div>
              <h1 className="text-xl font-bold text-white flex items-center gap-2">
                <StatusDot status={!streamErrors[cam.id] ? 'online' : 'offline'} />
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
              >
                <option value="" disabled>Select profile</option>
                {expandedProfiles.map((p) => (
                  <option key={p.id} value={p.id}>{p.name}{p.is_active ? ' (active)' : ''}</option>
                ))}
              </select>
            )}
            {expandedZones.length > 0 && (
              <button
                onClick={() => setShowZones((v) => !v)}
                className={cn(
                  'flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium transition-all',
                  showZones
                    ? 'bg-horizon-600/15 text-horizon-400 border border-horizon-500/20'
                    : 'btn-ghost'
                )}
                title={showZones ? 'Hide zone overlay' : 'Show zone overlay'}
              >
                <Layers className="w-3.5 h-3.5" />
                Zones
              </button>
            )}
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
            <Badge variant={!streamErrors[cam.id] ? 'live' : 'offline'}>
              {!streamErrors[cam.id] ? 'Live' : 'Offline'}
            </Badge>
          </div>
        </div>

        {expandedProfiles.length === 0 && (
          <UnconfiguredBanner cameraId={cam.id} />
        )}

        <div className={cn('grid gap-4', showTrace && 'lg:grid-cols-[minmax(0,1fr)_380px]')}>
          <div className="glass-card overflow-hidden self-start">
            <ExpandedFeed
              cam={cam}
              streamErrors={streamErrors}
              setStreamErrors={setStreamErrors}
              zones={expandedZones}
              showZones={showZones}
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
              <StatusDot status={!streamErrors[c.id] ? 'online' : 'offline'} />
              {c.name}
            </button>
          ))}
        </div>
      </div>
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
        <button
          onClick={() => setShowZones((v) => !v)}
          className={cn(
            'flex items-center gap-1.5 px-3 py-2 rounded-lg text-sm font-medium transition-all',
            showZones
              ? 'bg-horizon-600/15 text-horizon-400 border border-horizon-500/20'
              : 'btn-ghost'
          )}
          title={showZones ? 'Hide zone overlays' : 'Show zone overlays'}
        >
          <Layers className="w-4 h-4" />
          Zones
        </button>
      </div>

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
                <CameraTileFeed
                  cam={cam}
                  streamErrors={streamErrors}
                  setStreamErrors={setStreamErrors}
                  zones={camZones}
                  activeProfile={activeProf}
                  showZones={showZones}
                  onExpand={() => handleExpand(cam.id)}
                />
                {camProfiles.length === 0 && (
                  <UnconfiguredBanner cameraId={cam.id} />
                )}
                <div className="px-4 py-3 flex items-center justify-between">
                  <div className="flex items-center gap-2 min-w-0">
                    <StatusDot status={!streamErrors[cam.id] ? 'online' : 'offline'} />
                    <div className="min-w-0">
                      <span className="text-sm font-medium text-slate-200 block truncate">{cam.name}</span>
                      <span className="text-xs text-slate-500">{cam.resolution} @ {cam.fps}fps</span>
                    </div>
                  </div>
                  <Badge variant={!streamErrors[cam.id] ? 'live' : 'offline'}>
                    {!streamErrors[cam.id] ? 'Live' : 'Offline'}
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

// ── Camera tile feed with zone overlay + profile badge ──────────────────────

function CameraTileFeed({
  cam, streamErrors, setStreamErrors, zones, activeProfile, showZones, onExpand,
}: {
  cam: Camera;
  streamErrors: Record<number, boolean>;
  setStreamErrors: React.Dispatch<React.SetStateAction<Record<number, boolean>>>;
  zones: Zone[];
  activeProfile: CameraProfile | null;
  showZones: boolean;
  onExpand: () => void;
}) {
  const streamTicket = useStreamTicket(cam.id);
  const containerRef = useRef<HTMLDivElement>(null);
  const [dims, setDims] = useState({ w: 0, h: 0 });

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => {
      setDims({ w: entry.contentRect.width, h: entry.contentRect.height });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  return (
    <div ref={containerRef} className="aspect-video bg-slate-800/80 flex items-center justify-center relative">
      {streamErrors[cam.id] ? (
        <div className="text-center">
          <Video className="w-8 h-8 text-slate-600 mx-auto mb-2" />
          <p className="text-slate-500 text-sm">Stream unavailable</p>
          <p className="text-slate-600 text-xs mt-1">Pipeline may not be running</p>
          <button
            className="btn-ghost text-xs mt-2"
            onClick={() => setStreamErrors((prev) => ({ ...prev, [cam.id]: false }))}
          >
            Retry
          </button>
        </div>
      ) : (
        <WebRTCPlayer
          cameraId={cam.id}
          ticket={streamTicket}
          fallbackUrl={getStreamUrl(cam.id, streamTicket)}
          alt={`${cam.name} live feed`}
          className="w-full h-full object-contain"
          onError={() => setStreamErrors(prev => ({ ...prev, [cam.id]: true }))}
          onLoaded={() => setStreamErrors(prev => ({ ...prev, [cam.id]: false }))}
        />
      )}
      {/* Zone overlay (off by default) */}
      {showZones && zones.length > 0 && dims.w > 0 && dims.h > 0 && (
        <ZoneOverlay zones={zones} containerWidth={dims.w} containerHeight={dims.h} />
      )}
      {/* Profile badge */}
      {activeProfile && (
        <span className="absolute top-3 left-3 bg-blue-600 text-white text-xs px-2 py-0.5 rounded-full">
          {activeProfile.name}
        </span>
      )}
      {/* Expand button overlay */}
      <button
        onClick={onExpand}
        className="absolute top-3 right-3 p-1.5 rounded-lg bg-black/50 backdrop-blur-sm text-white
                   opacity-0 group-hover:opacity-100 transition-opacity hover:bg-black/70"
      >
        <Maximize2 className="w-4 h-4" />
      </button>
    </div>
  );
}

// ── Expanded feed with zone overlay ─────────────────────────────────────────

function ExpandedFeed({
  cam, streamErrors, setStreamErrors, zones, showZones,
}: {
  cam: Camera;
  streamErrors: Record<number, boolean>;
  setStreamErrors: React.Dispatch<React.SetStateAction<Record<number, boolean>>>;
  zones: Zone[];
  showZones: boolean;
}) {
  const streamTicket = useStreamTicket(cam.id);
  const containerRef = useRef<HTMLDivElement>(null);
  const [dims, setDims] = useState({ w: 0, h: 0 });

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => {
      setDims({ w: entry.contentRect.width, h: entry.contentRect.height });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  return (
    <div ref={containerRef} className="aspect-video bg-slate-800/80 flex items-center justify-center relative">
      {streamErrors[cam.id] ? (
        <div className="text-center">
          <Video className="w-12 h-12 text-slate-600 mx-auto mb-3" />
          <p className="text-slate-400">Stream unavailable</p>
          <p className="text-slate-500 text-sm mt-1">Pipeline may not be running</p>
          <button
            className="btn-ghost text-xs mt-3"
            onClick={() => setStreamErrors((prev) => ({ ...prev, [cam.id]: false }))}
          >
            Retry
          </button>
        </div>
      ) : (
        <WebRTCPlayer
          cameraId={cam.id}
          ticket={streamTicket}
          fallbackUrl={getStreamUrl(cam.id, streamTicket)}
          alt={`${cam.name} live feed`}
          className="w-full h-full object-contain"
          onError={() => setStreamErrors(prev => ({ ...prev, [cam.id]: true }))}
          onLoaded={() => setStreamErrors(prev => ({ ...prev, [cam.id]: false }))}
        />
      )}
      {showZones && zones.length > 0 && dims.w > 0 && dims.h > 0 && (
        <ZoneOverlay zones={zones} containerWidth={dims.w} containerHeight={dims.h} />
      )}
    </div>
  );
}
