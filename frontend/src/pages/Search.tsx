import { useCallback, useEffect, useState } from 'react';
import { Search as SearchIcon, SlidersHorizontal, X, Play, Image as ImageIcon } from 'lucide-react';
import { cn } from '@/lib/utils';
import { Badge } from '@/components/ui/Badge';
import {
  detectionSearch,
  cameras as camerasApi,
  type Alert,
  type Camera as CameraType,
  type DetectionSearchParams,
} from '@/lib/api';

const objectTypes = ['All Types', 'person', 'vehicle', 'car', 'truck', 'bicycle', 'animal', 'package'];

function localDayBoundary(value: string, endOfDay: boolean): string {
  const [year, month, day] = value.split('-').map(Number);
  const date = new Date(
    year,
    month - 1,
    day,
    endOfDay ? 23 : 0,
    endOfDay ? 59 : 0,
    endOfDay ? 59 : 0,
    endOfDay ? 999 : 0,
  );
  return date.toISOString();
}

export default function Search() {
  const [alertList, setAlertList] = useState<Alert[]>([]);
  const [cameraList, setCameraList] = useState<CameraType[]>([]);
  const [loading, setLoading] = useState(false);
  const [selectedAlert, setSelectedAlert] = useState<Alert | null>(null);

  // Filters
  const [objectType, setObjectType] = useState('All Types');
  const [cameraId, setCameraId] = useState<number | undefined>(undefined);
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [minConfidence, setMinConfidence] = useState(50);
  const [showFilters, setShowFilters] = useState(true);

  useEffect(() => {
    camerasApi.list().then(({ data }) => setCameraList(data)).catch(() => {});
  }, []);

  const handleSearch = useCallback(async () => {
    setLoading(true);
    const params: DetectionSearchParams = {
      limit: 100,
      min_confidence: minConfidence / 100,
    };
    if (objectType !== 'All Types') params.alert_type = objectType;
    if (cameraId) params.camera_id = cameraId;
    if (dateFrom) params.date_from = localDayBoundary(dateFrom, false);
    if (dateTo) params.date_to = localDayBoundary(dateTo, true);
    try {
      const { data } = await detectionSearch.list(params);
      setAlertList(data);
    } finally {
      setLoading(false);
    }
  }, [cameraId, dateFrom, dateTo, minConfidence, objectType]);

  useEffect(() => {
    const task = setTimeout(() => void handleSearch(), 0);
    return () => clearTimeout(task);
  }, [handleSearch]);

  const clearFilters = () => {
    setObjectType('All Types');
    setCameraId(undefined);
    setDateFrom('');
    setDateTo('');
    setMinConfidence(50);
  };

  return (
    <div className="space-y-6 animate-fade-in">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white">Smart Search</h1>
          <p className="text-sm text-slate-400 mt-1">Search past detections by type, camera, and time</p>
        </div>
        <button
          onClick={() => setShowFilters(!showFilters)}
          className={cn('btn-ghost flex items-center gap-2', showFilters && 'text-horizon-400')}
        >
          <SlidersHorizontal className="w-4 h-4" />
          Filters
        </button>
      </div>

      {/* Filter Panel */}
      {showFilters && (
        <div className="glass-card p-5 space-y-4 animate-slide-in-up">
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
            {/* Object Type */}
            <div>
              <label htmlFor="search-object-type" className="block text-xs font-medium text-slate-400 mb-1.5 uppercase tracking-wider">
                Object Type
              </label>
              <select
                id="search-object-type"
                value={objectType}
                onChange={(e) => setObjectType(e.target.value)}
                className="input-field"
              >
                {objectTypes.map(t => (
                  <option key={t} value={t}>{t === 'All Types' ? t : t.charAt(0).toUpperCase() + t.slice(1)}</option>
                ))}
              </select>
            </div>

            {/* Camera */}
            <div>
              <label htmlFor="search-camera" className="block text-xs font-medium text-slate-400 mb-1.5 uppercase tracking-wider">
                Camera
              </label>
              <select
                id="search-camera"
                value={cameraId ?? ''}
                onChange={(e) => setCameraId(e.target.value ? Number(e.target.value) : undefined)}
                className="input-field"
              >
                <option value="">All Cameras</option>
                {cameraList.map(c => (
                  <option key={c.id} value={c.id}>{c.name}</option>
                ))}
              </select>
            </div>

            {/* Date From */}
            <div>
              <label htmlFor="search-date-from" className="block text-xs font-medium text-slate-400 mb-1.5 uppercase tracking-wider">
                From
              </label>
              <input
                id="search-date-from"
                type="date"
                value={dateFrom}
                onChange={(e) => setDateFrom(e.target.value)}
                className="input-field"
              />
            </div>

            {/* Date To */}
            <div>
              <label htmlFor="search-date-to" className="block text-xs font-medium text-slate-400 mb-1.5 uppercase tracking-wider">
                To
              </label>
              <input
                id="search-date-to"
                type="date"
                value={dateTo}
                onChange={(e) => setDateTo(e.target.value)}
                className="input-field"
              />
            </div>
          </div>

          {/* Confidence slider */}
          <div className="flex items-center gap-4">
            <label htmlFor="search-confidence" className="text-xs font-medium text-slate-400 uppercase tracking-wider whitespace-nowrap">
              Min Confidence: {minConfidence}%
            </label>
            <input
              id="search-confidence"
              type="range"
              min={0}
              max={100}
              value={minConfidence}
              onChange={(e) => setMinConfidence(Number(e.target.value))}
              className="flex-1 accent-horizon-500 h-1.5"
            />
          </div>

          <div className="flex items-center justify-between pt-1">
            <button onClick={clearFilters} className="btn-ghost text-xs text-slate-500">
              <X className="w-3 h-3 inline mr-1" /> Clear Filters
            </button>
            <button onClick={handleSearch} className="btn-primary flex items-center gap-2">
              <SearchIcon className="w-4 h-4" /> Search
            </button>
          </div>
        </div>
      )}

      {/* Results */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
        {/* Results Grid */}
        <div className="xl:col-span-2">
          <div className="flex items-center justify-between mb-3">
            <p className="text-xs text-slate-400">
              {loading ? 'Searching...' : `${alertList.length} results found`}
            </p>
          </div>

          {loading ? (
            <div className="grid grid-cols-2 md:grid-cols-3 gap-3">
              {[...Array(6)].map((_, i) => (
                <div key={i} className="glass-card overflow-hidden">
                  <div className="skeleton-block aspect-video" />
                  <div className="p-3 space-y-2">
                    <div className="skeleton-block h-3 w-20" />
                    <div className="skeleton-block h-2 w-28" />
                  </div>
                </div>
              ))}
            </div>
          ) : alertList.length === 0 ? (
            <div className="glass-card p-12 text-center">
              <SearchIcon className="w-10 h-10 text-slate-600 mx-auto mb-3" />
              <p className="text-slate-400 font-medium">No detections found</p>
              <p className="text-slate-500 text-sm mt-1">Try adjusting your filters</p>
            </div>
          ) : (
            <div className="grid grid-cols-2 md:grid-cols-3 gap-3">
              {alertList.map((alert) => (
                <button
                  key={alert.id}
                  onClick={() => setSelectedAlert(alert)}
                  className={cn(
                    'glass-card-hover overflow-hidden text-left',
                    selectedAlert?.id === alert.id && 'ring-1 ring-horizon-500'
                  )}
                >
                  <div className="aspect-video bg-slate-800/80 flex items-center justify-center relative">
                    {alert.thumbnail_path ? (
                      <img
                        src={alert.thumbnail_path}
                        alt="Detection"
                        className="w-full h-full object-cover"
                        onError={(e) => {
                          (e.target as HTMLImageElement).style.display = 'none';
                          (e.target as HTMLImageElement).parentElement?.querySelector('.img-fallback')?.classList.remove('hidden');
                        }}
                      />
                    ) : null}
                    <div className={`img-fallback flex items-center justify-center ${alert.thumbnail_path ? 'hidden' : ''}`}>
                      <ImageIcon className="w-6 h-6 text-slate-600" />
                    </div>
                    {alert.clip_path && (
                      <div className="absolute bottom-2 right-2 p-1 rounded bg-black/60">
                        <Play className="w-3 h-3 text-white" />
                      </div>
                    )}
                  </div>
                  <div className="p-3">
                    <div className="flex items-center justify-between gap-1">
                      <span className="text-xs font-medium text-slate-200 truncate">
                        {alert.alert_type.replace(/_/g, ' ')}
                      </span>
                      <Badge variant={alert.severity === 'critical' ? 'critical' : alert.severity === 'high' ? 'high' : 'info'}>
                        {(alert.confidence * 100).toFixed(0)}%
                      </Badge>
                    </div>
                    <p className="text-[11px] text-slate-500 mt-1">
                      {new Date(alert.created_at).toLocaleString()}
                    </p>
                  </div>
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Detail Panel */}
        <div>
          {selectedAlert ? (
            <div className="glass-card overflow-hidden sticky top-6 animate-slide-in-right">
              <div className="aspect-video bg-slate-800/80 flex items-center justify-center">
                {selectedAlert.clip_path ? (
                  <video
                    src={selectedAlert.clip_path}
                    controls
                    className="w-full h-full object-contain"
                  />
                ) : selectedAlert.thumbnail_path ? (
                  <img
                    src={selectedAlert.thumbnail_path}
                    alt="Detection"
                    className="w-full h-full object-contain"
                  />
                ) : (
                  <p className="text-slate-500">No media available</p>
                )}
              </div>
              <div className="p-5 space-y-4">
                <h3 className="font-semibold text-lg text-white">
                  {selectedAlert.alert_type.replace(/_/g, ' ')}
                </h3>
                <div className="grid grid-cols-2 gap-3 text-sm">
                  <div>
                    <p className="text-xs text-slate-500 mb-0.5">Confidence</p>
                    <p className="text-slate-200 font-medium">{(selectedAlert.confidence * 100).toFixed(0)}%</p>
                  </div>
                  <div>
                    <p className="text-xs text-slate-500 mb-0.5">Severity</p>
                    <Badge variant={selectedAlert.severity === 'critical' ? 'critical' : selectedAlert.severity === 'high' ? 'high' : 'info'}>
                      {selectedAlert.severity}
                    </Badge>
                  </div>
                  <div>
                    <p className="text-xs text-slate-500 mb-0.5">Camera</p>
                    <p className="text-slate-200">{cameraList.find(c => c.id === selectedAlert.camera_id)?.name || `Camera ${selectedAlert.camera_id}`}</p>
                  </div>
                  <div>
                    <p className="text-xs text-slate-500 mb-0.5">Time</p>
                    <p className="text-slate-200">{new Date(selectedAlert.created_at).toLocaleString()}</p>
                  </div>
                </div>
              </div>
            </div>
          ) : (
            <div className="glass-card p-8 text-center">
              <SearchIcon className="w-8 h-8 text-slate-600 mx-auto mb-2" />
              <p className="text-slate-400 text-sm">Select a detection to view details</p>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
