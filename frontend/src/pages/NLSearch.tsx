import { useState } from 'react';
import { Search, Sparkles, Video, Clock, AlertTriangle } from 'lucide-react';
import { Card, CardContent } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { cameras as camerasApi, nlSearch, type Camera, type NLSearchResult } from '@/lib/api';
import { useEffect } from 'react';
import { formatTimeAgo } from '@/lib/utils';

const EXAMPLE_QUERIES = [
  'person near the back door',
  'vehicle in parking lot at night',
  'someone carrying a bag',
  'person at the entrance',
  'group of people gathering',
];

export default function NLSearch() {
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<NLSearchResult[]>([]);
  const [searching, setSearching] = useState(false);
  const [totalSearched, setTotalSearched] = useState(0);
  const [clipAvailable, setClipAvailable] = useState(true);
  const [hasSearched, setHasSearched] = useState(false);
  const [cameraList, setCameraList] = useState<Camera[]>([]);
  const [selectedCamera, setSelectedCamera] = useState<number | undefined>(undefined);
  const [hours, setHours] = useState(24);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [brokenThumbs, setBrokenThumbs] = useState<Record<number, boolean>>({});

  useEffect(() => {
    camerasApi.list().then(({ data }) => setCameraList(data)).catch(() => {});
  }, []);

  async function handleSearch() {
    const trimmed = query.trim();
    if (trimmed.length < 3) return;
    setSearching(true);
    setHasSearched(true);
    setSearchError(null);
    setBrokenThumbs({});
    try {
      const res = await nlSearch.search(trimmed, {
        camera_id: selectedCamera,
        hours,
      });
      setResults(res.data.results);
      setTotalSearched(res.data.total_frames_searched);
      setClipAvailable(res.data.clip_available);
    } catch (err: unknown) {
      const e = err as { response?: { status?: number; data?: { detail?: string } }; message?: string };
      if (e.response?.status === 503) {
        setClipAvailable(false);
        setSearchError(e.response.data?.detail || 'CLIP model is not available on this device');
      } else {
        setSearchError(e.response?.data?.detail || e.message || 'Search failed — please try again');
      }
      setResults([]);
      setTotalSearched(0);
    } finally {
      setSearching(false);
    }
  }

  function getCameraName(cameraId: number): string {
    return cameraList.find(c => c.id === cameraId)?.name || `Camera ${cameraId}`;
  }

  return (
    <div className="space-y-6 animate-fade-in">
      <div>
        <h1 className="text-2xl font-bold text-white flex items-center gap-2">
          <Sparkles className="w-6 h-6 text-violet-400" />
          AI Video Search
        </h1>
        <p className="text-sm text-slate-400 mt-1">Search video history using natural language</p>
      </div>

      {/* Search Bar */}
      <Card variant="glass">
        <CardContent>
          <div className="space-y-3">
            <div className="relative">
              <Search className="absolute left-4 top-1/2 -translate-y-1/2 w-5 h-5 text-slate-500" />
              <input
                type="text"
                aria-label="Natural language video search query"
                placeholder="Describe what you're looking for..."
                value={query}
                onChange={e => setQuery(e.target.value)}
                onKeyDown={e => e.key === 'Enter' && handleSearch()}
                className="w-full bg-slate-800/80 text-slate-200 rounded-xl pl-12 pr-4 py-3.5 text-sm border border-slate-700 focus:border-violet-500/50 focus:outline-none transition-colors"
              />
            </div>
            <div className="flex flex-wrap items-center gap-3">
              <select
                aria-label="Filter by camera"
                value={selectedCamera ?? ''}
                onChange={e => setSelectedCamera(e.target.value ? Number(e.target.value) : undefined)}
                className="bg-slate-800 text-slate-300 rounded-lg px-3 py-1.5 text-xs border border-slate-700"
              >
                <option value="">All cameras</option>
                {cameraList.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
              <select
                aria-label="Filter by time range"
                value={hours}
                onChange={e => setHours(Number(e.target.value))}
                className="bg-slate-800 text-slate-300 rounded-lg px-3 py-1.5 text-xs border border-slate-700"
              >
                <option value={12}>Last 12h</option>
                <option value={24}>Last 24h</option>
                <option value={48}>Last 48h</option>
                <option value={168}>Last 7 days</option>
              </select>
              <button
                type="button"
                onClick={handleSearch}
                disabled={searching || query.trim().length < 3}
                className="px-4 py-1.5 bg-violet-500 text-white rounded-lg text-xs font-medium hover:bg-violet-600 transition-colors disabled:opacity-50"
              >
                {searching ? 'Searching...' : 'Search'}
              </button>
            </div>
          </div>
        </CardContent>
      </Card>

      {/* Example Queries */}
      {!hasSearched && (
        <div>
          <p className="text-xs text-slate-500 mb-2">Try searching for:</p>
          <div className="flex flex-wrap gap-2">
            {EXAMPLE_QUERIES.map(eq => (
              <button
                key={eq}
                onClick={() => { setQuery(eq); }}
                className="px-3 py-1.5 rounded-lg bg-slate-800/50 text-xs text-slate-400 hover:text-slate-200 hover:bg-slate-700/50 transition-colors border border-slate-700/50"
              >
                "{eq}"
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Error / CLIP Not Available Warning */}
      {searchError && (
        <Card variant="glass">
          <CardContent>
            <div className="flex items-start gap-3 py-2">
              <AlertTriangle className="w-5 h-5 text-amber-400 flex-shrink-0 mt-0.5" />
              <div>
                <p className="text-sm text-amber-400 font-medium">
                  {!clipAvailable ? 'CLIP model not available' : 'Search failed'}
                </p>
                <p className="text-xs text-slate-400 mt-1">{searchError}</p>
              </div>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Results or Empty / Unprovisioned Notice */}
      {hasSearched && !searchError && !clipAvailable && (
        <Card variant="glass">
          <CardContent>
            <div className="flex items-start gap-3 py-4">
              <AlertTriangle className="w-5 h-5 text-amber-400 flex-shrink-0 mt-0.5" />
              <div>
                <p className="text-sm text-amber-400 font-medium">
                  Semantic frame search is not provisioned on this appliance
                </p>
                <p className="text-xs text-slate-400 mt-1">
                  Provision local CLIP/SigLIP weights on the GPU inference node to search frame embeddings.
                </p>
              </div>
            </div>
          </CardContent>
        </Card>
      )}

      {hasSearched && !searchError && (clipAvailable || results.length > 0) && (
        <div className="space-y-3">
          <p className="text-xs text-slate-500">
            {results.length} results from {totalSearched} frames searched
          </p>
          {results.length === 0 ? (
            <Card variant="glass">
              <CardContent>
                <div className="text-center py-12">
                  <Search className="w-10 h-10 text-slate-600 mx-auto mb-3" />
                  <p className="text-slate-400">No matching frames found</p>
                  <p className="text-slate-500 text-sm mt-1">Try a different query or expand the time range</p>
                </div>
              </CardContent>
            </Card>
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
              {results.map(result => (
                <Card key={result.frame_id} variant="glass">
                  <CardContent>
                    <div className="space-y-2">
                      {/* Frame thumbnail with graceful fallback */}
                      <div className="aspect-video bg-slate-800/80 rounded-lg overflow-hidden flex items-center justify-center">
                        {result.thumbnail_path && !brokenThumbs[result.frame_id] ? (
                          <img
                            src={result.thumbnail_path}
                            alt={`Matched frame from ${getCameraName(result.camera_id)}`}
                            loading="lazy"
                            onError={() =>
                              setBrokenThumbs((prev) => ({ ...prev, [result.frame_id]: true }))
                            }
                            className="w-full h-full object-cover"
                          />
                        ) : (
                          <Video className="w-8 h-8 text-slate-600" aria-hidden="true" />
                        )}
                      </div>
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-2">
                          <Badge variant="info">
                            similarity {result.similarity.toFixed(2)} (uncalibrated)
                          </Badge>
                          <span className="text-xs text-slate-400">
                            {getCameraName(result.camera_id)}
                          </span>
                        </div>
                      </div>
                      <div className="flex items-center gap-1.5 text-[11px] text-slate-500">
                        <Clock className="w-3 h-3" />
                        <span>{formatTimeAgo(result.created_at)}</span>
                      </div>
                      {result.detected_objects && result.detected_objects.length > 0 && (
                        <div className="flex flex-wrap gap-1">
                          {result.detected_objects.map((obj, i) => (
                            <span key={i} className="px-1.5 py-0.5 rounded bg-slate-800 text-[10px] text-slate-400">
                              {obj}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  </CardContent>
                </Card>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
