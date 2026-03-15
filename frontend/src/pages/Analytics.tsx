import { useEffect, useState } from 'react';
import { BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer } from 'recharts';
import { analytics, system, type SystemHealth } from '../lib/api';

interface AlertSummary {
  alert_type: string;
  count: number;
  last_seen: string | null;
}

export default function Analytics() {
  const [alertSummary, setAlertSummary] = useState<AlertSummary[]>([]);
  const [health, setHealth] = useState<SystemHealth | null>(null);
  const [peopleCount, setPeopleCount] = useState({ entered_today: 0, exited_today: 0, currently_inside: 0 });

  useEffect(() => {
    analytics.alertSummary(7).then(({ data }) => setAlertSummary(data));
    analytics.peopleCount().then(({ data }) => setPeopleCount(data));
    system.health().then(({ data }) => setHealth(data)).catch(() => {});

    const interval = setInterval(() => {
      analytics.peopleCount().then(({ data }) => setPeopleCount(data));
      system.health().then(({ data }) => setHealth(data)).catch(() => {});
    }, 10000);

    return () => clearInterval(interval);
  }, []);

  const formatUptime = (seconds: number) => {
    const days = Math.floor(seconds / 86400);
    const hours = Math.floor((seconds % 86400) / 3600);
    return `${days}d ${hours}h`;
  };

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-bold">Business Analytics</h1>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="bg-gray-900 rounded-xl border border-gray-800 p-6 text-center">
          <div className="text-4xl font-bold text-blue-400">{peopleCount.currently_inside}</div>
          <div className="text-gray-500 mt-1">Currently Inside</div>
        </div>
        <div className="bg-gray-900 rounded-xl border border-gray-800 p-6 text-center">
          <div className="text-4xl font-bold text-green-400">{peopleCount.entered_today}</div>
          <div className="text-gray-500 mt-1">Entered Today</div>
        </div>
        <div className="bg-gray-900 rounded-xl border border-gray-800 p-6 text-center">
          <div className="text-4xl font-bold text-orange-400">{peopleCount.exited_today}</div>
          <div className="text-gray-500 mt-1">Exited Today</div>
        </div>
      </div>

      {alertSummary.length > 0 && (
        <div className="bg-gray-900 rounded-xl border border-gray-800 p-6">
          <h2 className="text-lg font-semibold mb-4">Alert Summary (Last 7 Days)</h2>
          <ResponsiveContainer width="100%" height={300}>
            <BarChart data={alertSummary}>
              <CartesianGrid strokeDasharray="3 3" stroke="#374151" />
              <XAxis dataKey="alert_type" stroke="#9ca3af" fontSize={12} />
              <YAxis stroke="#9ca3af" fontSize={12} />
              <Tooltip
                contentStyle={{ background: '#1f2937', border: '1px solid #374151', borderRadius: '8px' }}
                labelStyle={{ color: '#e5e7eb' }}
              />
              <Bar dataKey="count" fill="#3b82f6" radius={[4, 4, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}

      {health && (
        <div className="bg-gray-900 rounded-xl border border-gray-800 p-6">
          <h2 className="text-lg font-semibold mb-4">System Health</h2>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
            <HealthMetric label="CPU" value={`${health.cpu_percent.toFixed(0)}%`} warn={health.cpu_percent > 80} />
            <HealthMetric label="Memory" value={`${health.memory_percent.toFixed(0)}%`} warn={health.memory_percent > 80} />
            <HealthMetric label="Disk" value={`${health.disk_percent.toFixed(0)}%`} warn={health.disk_percent > 80} />
            <HealthMetric label="GPU Temp" value={health.gpu_temp_c ? `${health.gpu_temp_c.toFixed(0)}°C` : 'N/A'} warn={(health.gpu_temp_c || 0) > 80} />
            <HealthMetric label="CPU Temp" value={health.cpu_temp_c ? `${health.cpu_temp_c.toFixed(0)}°C` : 'N/A'} warn={(health.cpu_temp_c || 0) > 80} />
            <HealthMetric label="Disk Used" value={`${health.disk_used_gb.toFixed(1)} GB`} warn={false} />
            <HealthMetric label="Uptime" value={formatUptime(health.uptime_seconds)} warn={false} />
            <HealthMetric label="Mode" value={health.safe_mode ? 'SAFE MODE' : 'Normal'} warn={health.safe_mode} />
          </div>
        </div>
      )}
    </div>
  );
}

function HealthMetric({ label, value, warn }: { label: string; value: string; warn: boolean }) {
  return (
    <div className={`rounded-lg p-3 ${warn ? 'bg-red-900/30 border border-red-800' : 'bg-gray-800'}`}>
      <div className="text-gray-400 text-xs">{label}</div>
      <div className={`text-lg font-semibold ${warn ? 'text-red-400' : 'text-gray-200'}`}>{value}</div>
    </div>
  );
}
