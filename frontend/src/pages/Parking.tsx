import { useEffect, useState } from 'react';
import { ParkingCircle, Car, CheckCircle, AlertCircle, Clock, AlertTriangle } from 'lucide-react';
import { cn } from '@/lib/utils';
import { StatCard } from '@/components/ui/StatCard';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { StatCardSkeleton } from '@/components/ui/Skeleton';
import { parking, type ParkingSummary } from '@/lib/api';

const spotConfig: Record<string, { color: string; border: string; label: string; icon: typeof Car }> = {
  empty: { color: 'bg-emerald-500/10', border: 'border-emerald-500/30', label: 'Available', icon: CheckCircle },
  occupied: { color: 'bg-red-500/10', border: 'border-red-500/30', label: 'Occupied', icon: Car },
  unverified: { color: 'bg-amber-500/10', border: 'border-amber-500/30', label: 'Unverified', icon: AlertCircle },
  waiting: { color: 'bg-blue-500/10', border: 'border-blue-500/30', label: 'Just Arrived', icon: Clock },
};

interface ParkingSpot {
  zone_id: number;
  status: string;
  is_occupied: boolean;
  person_verified: boolean;
}

export default function Parking() {
  const [summary, setSummary] = useState<ParkingSummary | null>(null);
  const [spots, setSpots] = useState<ParkingSpot[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([
      parking.summary().then(({ data }) => setSummary(data)),
      parking.status().then(({ data }) => setSpots(Array.isArray(data) ? data : [])),
    ])
      .catch(() => {
        setError('Could not load parking telemetry. Verify that the parking pipeline is running.');
      })
      .finally(() => setLoading(false));

    const interval = setInterval(() => {
      parking.summary().then(({ data }) => {
        setSummary(data);
        setError(null);
      }).catch(() => {});
      parking.status().then(({ data }) => {
        if (Array.isArray(data)) setSpots(data);
      }).catch(() => {});
    }, 5000);

    return () => clearInterval(interval);
  }, []);

  if (loading) {
    return (
      <div className="space-y-6 animate-fade-in">
        <h1 className="text-2xl font-bold text-white">Parking</h1>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          {[...Array(4)].map((_, i) => <StatCardSkeleton key={i} />)}
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6 animate-fade-in">
      <div>
        <h1 className="text-2xl font-bold text-white">Parking</h1>
        <p className="text-sm text-slate-400 mt-1">Real-time parking lot status</p>
      </div>

      {error && (
        <div
          role="alert"
          className="rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-300 flex items-center gap-2"
        >
          <AlertTriangle className="w-4 h-4 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      {/* Summary Stats */}
      {summary && (
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
          <StatCard title="Total Spots" value={summary.total_spots} icon={ParkingCircle} color="slate" />
          <StatCard title="Occupied" value={summary.occupied} icon={Car} color="red" />
          <StatCard title="Available" value={summary.available} icon={CheckCircle} color="emerald" />
          <StatCard title="Verified" value={summary.verified} icon={AlertCircle} color="blue" />
        </div>
      )}

      {/* Parking Grid */}
      <Card variant="glass">
        <CardHeader>
          <CardTitle>Parking Lot Map</CardTitle>
        </CardHeader>
        <CardContent>
          {spots.length === 0 ? (
            <div className="text-center py-12">
              <ParkingCircle className="w-10 h-10 text-slate-600 mx-auto mb-3" />
              <p className="text-slate-400 font-medium">No parking spots configured</p>
              <p className="text-slate-500 text-sm mt-1">
                Draw parking zone polygons under a camera&apos;s profiles (<code className="font-mono text-xs text-slate-300">/cameras/:id/profiles</code>) to enable parking intelligence
              </p>
            </div>
          ) : (
            <div className="grid grid-cols-4 sm:grid-cols-6 md:grid-cols-8 lg:grid-cols-10 gap-2">
              {spots.map((spot) => {
                const config = spotConfig[spot.status] || spotConfig.empty;
                const Icon = config.icon;
                return (
                  <div
                    key={spot.zone_id}
                    className={cn(
                      'rounded-lg border p-3 text-center transition-all duration-200 hover:scale-105',
                      config.color, config.border
                    )}
                  >
                    <Icon className="w-4 h-4 mx-auto mb-1 text-slate-400" />
                    <div className="text-sm font-bold text-slate-200">#{spot.zone_id}</div>
                    <div className="text-[10px] text-slate-500 mt-0.5">{config.label}</div>
                  </div>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Legend */}
      <div className="flex flex-wrap gap-4 text-xs text-slate-500">
        {Object.entries(spotConfig).map(([key, config]) => (
          <div key={key} className="flex items-center gap-2">
            <div className={cn('w-4 h-4 rounded border', config.color, config.border)} />
            {config.label}
          </div>
        ))}
      </div>
    </div>
  );
}
