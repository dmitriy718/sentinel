import { useEffect, useState } from 'react';
import { Video, Maximize2, X } from 'lucide-react';
import { cn } from '@/lib/utils';
import { Badge, StatusDot } from '@/components/ui/Badge';
import { CameraFeedSkeleton } from '@/components/ui/Skeleton';
import { cameras as camerasApi, type Camera } from '@/lib/api';
import { useStreamTicket, getStreamUrl } from '@/hooks/useStreamTicket';

export default function LiveView() {
  const [cameraList, setCameraList] = useState<Camera[]>([]);
  const [expandedCamera, setExpandedCamera] = useState<number | null>(null);
  const [streamErrors, setStreamErrors] = useState<Record<number, boolean>>({});
  const [loading, setLoading] = useState(true);
  const streamTicket = useStreamTicket();

  useEffect(() => {
    camerasApi.list().then(({ data }) => {
      setCameraList(data);
      setLoading(false);
    });
  }, []);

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

  // Full-screen expanded view
  if (expandedCamera !== null) {
    const cam = cameraList.find(c => c.id === expandedCamera);
    if (!cam) return null;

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
          <Badge variant={!streamErrors[cam.id] ? 'live' : 'offline'}>
            {!streamErrors[cam.id] ? 'Live' : 'Offline'}
          </Badge>
        </div>

        <div className="glass-card overflow-hidden">
          <div className="aspect-video bg-slate-800/80 flex items-center justify-center">
            {streamErrors[cam.id] ? (
              <div className="text-center">
                <Video className="w-12 h-12 text-slate-600 mx-auto mb-3" />
                <p className="text-slate-400">Stream unavailable</p>
                <p className="text-slate-500 text-sm mt-1">Pipeline may not be running</p>
              </div>
            ) : (
              <img
                src={getStreamUrl(cam.id, streamTicket)}
                alt={`${cam.name} live feed`}
                className="w-full h-full object-contain"
                onError={() => setStreamErrors(prev => ({ ...prev, [cam.id]: true }))}
              />
            )}
          </div>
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
          {cameraList.map((cam) => (
            <div
              key={cam.id}
              className="glass-card-hover overflow-hidden group"
            >
              <div className="aspect-video bg-slate-800/80 flex items-center justify-center relative">
                {streamErrors[cam.id] ? (
                  <div className="text-center">
                    <Video className="w-8 h-8 text-slate-600 mx-auto mb-2" />
                    <p className="text-slate-500 text-sm">Stream unavailable</p>
                    <p className="text-slate-600 text-xs mt-1">Pipeline may not be running</p>
                  </div>
                ) : (
                  <img
                    src={getStreamUrl(cam.id, streamTicket)}
                    alt={`${cam.name} live feed`}
                    className="w-full h-full object-contain"
                    onError={() => setStreamErrors(prev => ({ ...prev, [cam.id]: true }))}
                  />
                )}
                {/* Expand button overlay */}
                <button
                  onClick={() => handleExpand(cam.id)}
                  className="absolute top-3 right-3 p-1.5 rounded-lg bg-black/50 backdrop-blur-sm text-white
                             opacity-0 group-hover:opacity-100 transition-opacity hover:bg-black/70"
                >
                  <Maximize2 className="w-4 h-4" />
                </button>
              </div>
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
          ))}
        </div>
      )}
    </div>
  );
}
