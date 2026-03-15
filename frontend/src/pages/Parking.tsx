import { useEffect, useState } from 'react';
import { parking, type ParkingSummary } from '../lib/api';

const spotColors: Record<string, string> = {
  empty: 'bg-green-900/50 border-green-700',
  occupied: 'bg-red-900/50 border-red-700',
  unverified: 'bg-yellow-900/50 border-yellow-700',
  waiting: 'bg-blue-900/50 border-blue-700',
};

const spotLabels: Record<string, string> = {
  empty: 'Available',
  occupied: 'Occupied (Verified)',
  unverified: 'Unverified',
  waiting: 'Just Arrived',
};

export default function Parking() {
  const [summary, setSummary] = useState<ParkingSummary | null>(null);
  const [spots, setSpots] = useState<Array<{ zone_id: number; status: string; is_occupied: boolean; person_verified: boolean }>>([]);

  useEffect(() => {
    parking.summary().then(({ data }) => setSummary(data));
    parking.status().then(({ data }) => setSpots(data));

    const interval = setInterval(() => {
      parking.summary().then(({ data }) => setSummary(data));
      parking.status().then(({ data }) => setSpots(data));
    }, 5000);

    return () => clearInterval(interval);
  }, []);

  return (
    <div>
      <h1 className="text-2xl font-bold mb-6">Parking Dashboard</h1>

      {summary && (
        <div className="grid grid-cols-2 md:grid-cols-5 gap-4 mb-8">
          <StatCard label="Total Spots" value={summary.total_spots} color="text-gray-300" />
          <StatCard label="Occupied" value={summary.occupied} color="text-red-400" />
          <StatCard label="Available" value={summary.available} color="text-green-400" />
          <StatCard label="Verified" value={summary.verified} color="text-blue-400" />
          <StatCard label="Unverified" value={summary.unverified} color="text-yellow-400" />
        </div>
      )}

      {spots.length === 0 ? (
        <div className="bg-gray-900 rounded-xl border border-gray-800 p-12 text-center">
          <p className="text-gray-500">No parking spots configured</p>
          <p className="text-gray-600 text-sm mt-2">
            Draw parking zone polygons in Settings to enable parking intelligence
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-4 md:grid-cols-6 lg:grid-cols-8 gap-3">
          {spots.map((spot) => (
            <div
              key={spot.zone_id}
              className={`rounded-lg border p-4 text-center ${spotColors[spot.status]}`}
            >
              <div className="text-lg font-bold">#{spot.zone_id}</div>
              <div className="text-xs mt-1 text-gray-400">
                {spotLabels[spot.status]}
              </div>
            </div>
          ))}
        </div>
      )}

      <div className="mt-8 flex gap-4 text-sm text-gray-500">
        <div className="flex items-center gap-2">
          <div className="w-4 h-4 rounded bg-green-900/50 border border-green-700" />
          Available
        </div>
        <div className="flex items-center gap-2">
          <div className="w-4 h-4 rounded bg-red-900/50 border border-red-700" />
          Occupied
        </div>
        <div className="flex items-center gap-2">
          <div className="w-4 h-4 rounded bg-yellow-900/50 border border-yellow-700" />
          Unverified
        </div>
      </div>
    </div>
  );
}

function StatCard({ label, value, color }: { label: string; value: number; color: string }) {
  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800 p-4 text-center">
      <div className={`text-3xl font-bold ${color}`}>{value}</div>
      <div className="text-gray-500 text-sm mt-1">{label}</div>
    </div>
  );
}
