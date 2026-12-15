import { useEffect, useState } from 'react';
import { Car, Plus, Trash2, AlertTriangle, Search } from 'lucide-react';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { StatCard } from '@/components/ui/StatCard';
import { formatTimeAgo } from '@/lib/utils';
import { alpr as alprApi, type PlateRead, type VOI, type PlateStats } from '@/lib/api';

export default function ALPR() {
  const [reads, setReads] = useState<PlateRead[]>([]);
  const [voiList, setVoiList] = useState<VOI[]>([]);
  const [stats, setStats] = useState<PlateStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [searchPlate, setSearchPlate] = useState('');
  const [showVOIForm, setShowVOIForm] = useState(false);
  const [newPlate, setNewPlate] = useState('');
  const [newLabel, setNewLabel] = useState('');
  const [brokenThumbs, setBrokenThumbs] = useState<Record<number, boolean>>({});

  useEffect(() => {
    loadData();
    const interval = setInterval(loadData, 30000);
    return () => clearInterval(interval);
  }, []);

  async function loadData() {
    try {
      const [readsRes, voiRes, statsRes] = await Promise.all([
        alprApi.reads(),
        alprApi.voiList(),
        alprApi.stats(),
      ]);
      setReads(readsRes.data);
      setVoiList(voiRes.data);
      setStats(statsRes.data);
    } finally {
      setLoading(false);
    }
  }

  async function handleSearch() {
    const res = await alprApi.reads({ plate: searchPlate || undefined });
    setReads(res.data);
  }

  async function handleCreateVOI() {
    if (!newPlate.trim() || !newLabel.trim()) return;
    await alprApi.voiCreate({ plate_text: newPlate, label: newLabel });
    setShowVOIForm(false);
    setNewPlate('');
    setNewLabel('');
    loadData();
  }

  async function handleDeleteVOI(id: number) {
    await alprApi.voiDelete(id);
    loadData();
  }

  const voiPlates = new Set(voiList.map(v => v.plate_text));

  if (loading) {
    return (
      <div className="space-y-6 animate-fade-in">
        <h1 className="text-2xl font-bold text-white">License Plates</h1>
        <p className="text-sm text-slate-400">Loading...</p>
      </div>
    );
  }

  return (
    <div className="space-y-6 animate-fade-in">
      <div>
        <h1 className="text-2xl font-bold text-white">License Plates</h1>
        <p className="text-sm text-slate-400 mt-1">ALPR reads, search, and vehicle-of-interest tracking</p>
      </div>

      {/* Stats */}
      {stats && (
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
          <StatCard title="Reads Today" value={stats.total_reads_today} icon={Car} color="blue" />
          <StatCard title="Unique Plates" value={stats.unique_plates_today} icon={Car} color="emerald" />
          <StatCard title="This Week" value={stats.total_reads_week} icon={Car} color="amber" />
          <StatCard title="VOI Matches" value={stats.voi_matches_today} icon={AlertTriangle} color="red" />
        </div>
      )}

      <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
        {/* Plate Reads */}
        <div className="xl:col-span-2 space-y-4">
          {/* Search Bar */}
          <div className="flex gap-2">
            <div className="relative flex-1">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-slate-500" />
              <input
                type="text"
                placeholder="Search plates..."
                value={searchPlate}
                onChange={e => setSearchPlate(e.target.value)}
                onKeyDown={e => e.key === 'Enter' && handleSearch()}
                className="w-full bg-slate-800 text-slate-200 rounded-lg pl-10 pr-3 py-2 text-sm border border-slate-700"
              />
            </div>
            <button onClick={handleSearch} className="px-4 py-2 bg-horizon-500 text-white rounded-lg text-sm hover:bg-horizon-600">
              Search
            </button>
          </div>

          <Card variant="glass">
            <CardHeader>
              <CardTitle>Recent Reads</CardTitle>
            </CardHeader>
            <CardContent>
              {reads.length === 0 ? (
                <div className="text-center py-8">
                  <Car className="w-10 h-10 text-slate-600 mx-auto mb-3" />
                  <p className="text-slate-400">No plate reads recorded</p>
                </div>
              ) : (
                <div className="space-y-2">
                  {reads.map(read => (
                    <div key={read.id} className="flex items-center justify-between p-3 rounded-lg bg-slate-800/50">
                      <div className="flex items-center gap-3">
                        <div className="w-16 h-11 rounded bg-slate-900/90 border border-slate-700 overflow-hidden flex items-center justify-center flex-shrink-0">
                          {read.thumbnail_path && !brokenThumbs[read.id] ? (
                            <img
                              src={read.thumbnail_path}
                              alt={`License plate ${read.plate_text}`}
                              loading="lazy"
                              onError={() =>
                                setBrokenThumbs((prev) => ({ ...prev, [read.id]: true }))
                              }
                              className="w-full h-full object-cover"
                            />
                          ) : (
                            <Car className="w-4 h-4 text-slate-500" aria-hidden="true" />
                          )}
                        </div>
                        <div className="bg-slate-900 border border-slate-600 rounded px-3 py-1 font-mono text-sm font-bold text-white tracking-wider">
                          {read.plate_text}
                        </div>
                        <div>
                          <div className="flex items-center gap-2">
                            {voiPlates.has(read.plate_text) && (
                              <Badge variant="critical">VOI</Badge>
                            )}
                            {read.direction && (
                              <span className="text-xs text-slate-400">{read.direction}</span>
                            )}
                          </div>
                          <p className="text-[11px] text-slate-500 mt-0.5">
                            Camera {read.camera_id} · {formatTimeAgo(read.created_at)} · {(read.confidence * 100).toFixed(0)}%
                          </p>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>
        </div>

        {/* Vehicles of Interest */}
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-300 uppercase tracking-wider">Vehicles of Interest</h3>
            <button
              onClick={() => setShowVOIForm(!showVOIForm)}
              className="p-1.5 rounded-lg bg-slate-700 hover:bg-slate-600 transition-colors"
            >
              <Plus className="w-4 h-4 text-slate-300" />
            </button>
          </div>

          {showVOIForm && (
            <Card variant="glass">
              <CardContent>
                <div className="space-y-2">
                  <input
                    type="text"
                    placeholder="Plate number..."
                    value={newPlate}
                    onChange={e => setNewPlate(e.target.value.toUpperCase())}
                    className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700 font-mono"
                  />
                  <input
                    type="text"
                    placeholder="Label (e.g., Known shoplifter)..."
                    value={newLabel}
                    onChange={e => setNewLabel(e.target.value)}
                    className="w-full bg-slate-800 text-slate-200 rounded-lg px-3 py-2 text-sm border border-slate-700"
                  />
                  <button onClick={handleCreateVOI} className="w-full px-3 py-2 bg-red-500/20 text-red-400 rounded-lg text-sm hover:bg-red-500/30">
                    Add to Watch List
                  </button>
                </div>
              </CardContent>
            </Card>
          )}

          {voiList.length === 0 ? (
            <Card variant="glass">
              <CardContent>
                <div className="text-center py-6">
                  <p className="text-slate-500 text-sm">No vehicles flagged</p>
                </div>
              </CardContent>
            </Card>
          ) : (
            <div className="space-y-2">
              {voiList.map(voi => (
                <Card key={voi.id} variant="glass">
                  <CardContent>
                    <div className="flex items-center justify-between">
                      <div>
                        <div className="bg-red-900/20 border border-red-800/30 rounded px-2 py-0.5 font-mono text-sm font-bold text-red-300 tracking-wider inline-block">
                          {voi.plate_text}
                        </div>
                        <p className="text-xs text-slate-400 mt-1">{voi.label}</p>
                        {voi.notes && <p className="text-[11px] text-slate-500 mt-0.5">{voi.notes}</p>}
                      </div>
                      <button
                        onClick={() => handleDeleteVOI(voi.id)}
                        className="p-1.5 rounded hover:bg-red-500/10 text-slate-500 hover:text-red-400"
                      >
                        <Trash2 className="w-4 h-4" />
                      </button>
                    </div>
                  </CardContent>
                </Card>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
