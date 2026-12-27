import { useCallback, useEffect, useState } from 'react';
import { Flame, RefreshCw, AlertTriangle } from 'lucide-react';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { cameras as camerasApi, heatmap as heatmapApi, type Camera, type HeatmapData } from '@/lib/api';
import { useStreamTicket } from '@/hooks/useStreamTicket';
import { cn } from '@/lib/utils';

function HeatmapGrid({
  data,
  backdropUrl,
}: {
  data: HeatmapData;
  backdropUrl?: string;
}) {
  const max = Math.max(...data.grid_data.flat(), 1);
  const [brokenUrl, setBrokenUrl] = useState<string | null>(null);
  const showBackdrop = Boolean(backdropUrl && brokenUrl !== backdropUrl);

  return (
    <div>
      <div className="relative rounded-lg overflow-hidden bg-slate-950/70 p-0.5">
        {showBackdrop && backdropUrl && (
          <img
            src={backdropUrl}
            alt={`Camera ${data.camera_id} reference frame`}
            onError={() => setBrokenUrl(backdropUrl)}
            className="absolute inset-0 w-full h-full object-cover opacity-35 pointer-events-none"
          />
        )}
        <div className="relative space-y-0.5">
          {data.grid_data.map((row, rowIdx) => (
            <div key={rowIdx} className="flex gap-0.5">
              {row.map((value, colIdx) => {
                const intensity = value / max;
                let bg = 'bg-slate-800/40';
                if (intensity > 0 && intensity < 0.15) bg = 'bg-blue-900/30';
                else if (intensity < 0.3) bg = 'bg-blue-800/40';
                else if (intensity < 0.45) bg = 'bg-cyan-700/50';
                else if (intensity < 0.6) bg = 'bg-green-600/50';
                else if (intensity < 0.75) bg = 'bg-yellow-500/50';
                else if (intensity < 0.9) bg = 'bg-orange-500/60';
                else if (intensity >= 0.9) bg = 'bg-red-500/70';

                return (
                  <div
                    key={colIdx}
                    className={cn('flex-1 aspect-square rounded-sm transition-colors', bg)}
                    title={`${value} detections`}
                  />
                );
              })}
            </div>
          ))}
        </div>
      </div>
      {/* Legend */}
      <div className="flex items-center justify-end gap-1 mt-3">
        <span className="text-[9px] text-slate-500">Low</span>
        <div className="w-3 h-3 rounded-sm bg-slate-800/40" />
        <div className="w-3 h-3 rounded-sm bg-blue-900/30" />
        <div className="w-3 h-3 rounded-sm bg-cyan-700/50" />
        <div className="w-3 h-3 rounded-sm bg-green-600/50" />
        <div className="w-3 h-3 rounded-sm bg-yellow-500/50" />
        <div className="w-3 h-3 rounded-sm bg-orange-500/60" />
        <div className="w-3 h-3 rounded-sm bg-red-500/70" />
        <span className="text-[9px] text-slate-500">High</span>
      </div>
    </div>
  );
}

export default function Heatmap() {
  const [cameraList, setCameraList] = useState<Camera[]>([]);
  const [selectedCamera, setSelectedCamera] = useState<number | null>(null);
  const [heatmapData, setHeatmapData] = useState<HeatmapData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const previewTicket = useStreamTicket(selectedCamera ?? 0, 'preview');
  const previewUrl =
    selectedCamera !== null && previewTicket
      ? `/api/stream/${selectedCamera}/preview?ticket=${encodeURIComponent(previewTicket)}`
      : '';

  useEffect(() => {
    camerasApi
      .list()
      .then(({ data }) => {
        setCameraList(data);
        if (data.length > 0) setSelectedCamera(data[0].id);
        setError(null);
      })
      .catch(() => setError('Could not load cameras.'))
      .finally(() => setLoading(false));
  }, []);

  const loadHeatmap = useCallback(async () => {
    if (!selectedCamera) return;
    try {
      const res = await heatmapApi.get(selectedCamera);
      setHeatmapData(res.data);
      setError(null);
    } catch {
      setHeatmapData(null);
      setError('Could not load heatmap data for this camera.');
    }
  }, [selectedCamera]);

  useEffect(() => {
    const initialLoad = setTimeout(() => void loadHeatmap(), 0);
    const interval = setInterval(() => void loadHeatmap(), 15000);
    return () => {
      clearTimeout(initialLoad);
      clearInterval(interval);
    };
  }, [loadHeatmap]);

  if (loading) {
    return (
      <div className="space-y-6 animate-fade-in">
        <h1 className="text-2xl font-bold text-white">Heat Map</h1>
        <p className="text-sm text-slate-400">Loading cameras...</p>
      </div>
    );
  }

  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white">Heat Map</h1>
          <p className="text-sm text-slate-400 mt-1">Spatial detection density — where activity concentrates</p>
        </div>
        <div className="flex items-center gap-3">
          <select
            aria-label="Select camera for heat map"
            value={selectedCamera ?? ''}
            onChange={e => setSelectedCamera(Number(e.target.value))}
            className="bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
          >
            {cameraList.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
          <button
            type="button"
            aria-label="Refresh heat map"
            onClick={loadHeatmap}
            className="p-2 rounded-lg bg-slate-700 hover:bg-slate-600 transition-colors"
          >
            <RefreshCw className="w-4 h-4 text-slate-300" aria-hidden="true" />
          </button>
        </div>
      </div>

      {error && (
        <div role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-300 flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      <Card variant="glass">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Flame className="w-5 h-5 text-orange-400" />
            Detection Density Grid
            {heatmapData && (
              <span className="text-xs text-slate-500 font-normal ml-2">
                {heatmapData.total_detections} total detections ({heatmapData.source})
              </span>
            )}
          </CardTitle>
        </CardHeader>
        <CardContent>
          {heatmapData && heatmapData.total_detections > 0 ? (
            <div className="max-w-2xl mx-auto">
              <HeatmapGrid key={selectedCamera ?? 'none'} data={heatmapData} backdropUrl={previewUrl} />
            </div>
          ) : (
            <div className="text-center py-16">
              <Flame className="w-10 h-10 text-slate-600 mx-auto mb-3" />
              <p className="text-slate-400 font-medium">No heatmap data yet</p>
              <p className="text-slate-500 text-sm mt-1">Detection data accumulates as the pipeline processes frames</p>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
