import { useEffect, useState } from 'react';
import { BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer } from 'recharts';
import { Activity, Cpu, HardDrive, Thermometer, Clock, Shield, Users, TrendingUp } from 'lucide-react';
import { cn, formatUptime } from '@/lib/utils';
import { StatCard } from '@/components/ui/StatCard';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { StatCardSkeleton } from '@/components/ui/Skeleton';
import { analytics, systemApi, type SystemHealth } from '@/lib/api';

interface AlertSummary {
  alert_type: string;
  count: number;
  last_seen: string | null;
}

const heatmapHours = Array.from({ length: 24 }, (_, i) => i);
const heatmapDays = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

function generateMockHeatmap() {
  return heatmapDays.map(day =>
    heatmapHours.map(hour => {
      const isWeekend = day === 'Sat' || day === 'Sun';
      const isPeak = hour >= 9 && hour <= 17;
      const isLunch = hour >= 11 && hour <= 13;
      let base = Math.random() * 3;
      if (isPeak && !isWeekend) base += 5 + Math.random() * 8;
      if (isLunch && !isWeekend) base += 4;
      if (isWeekend) base *= 0.4;
      return Math.round(base);
    })
  );
}

function HeatmapCell({ value, max }: { value: number; max: number }) {
  const intensity = max > 0 ? value / max : 0;
  const bg = intensity === 0
    ? 'bg-slate-800/50'
    : intensity < 0.25
    ? 'bg-blue-900/40'
    : intensity < 0.5
    ? 'bg-blue-700/50'
    : intensity < 0.75
    ? 'bg-blue-500/60'
    : 'bg-blue-400/70';

  return (
    <div
      className={cn('w-full aspect-square rounded-sm transition-colors', bg)}
      title={`${value} detections`}
    />
  );
}

function SystemGauge({ label, value, icon: Icon, warn, unit }: {
  label: string; value: string; icon: typeof Cpu; warn: boolean; unit?: string;
}) {
  return (
    <div className={cn(
      'glass-card p-4 flex items-center gap-3',
      warn && 'border-red-500/30 bg-red-500/5'
    )}>
      <div className={cn('p-2 rounded-lg', warn ? 'bg-red-500/10 text-red-400' : 'bg-slate-700/50 text-slate-400')}>
        <Icon className="w-4 h-4" />
      </div>
      <div className="min-w-0">
        <p className="text-xs text-slate-500">{label}</p>
        <p className={cn('text-lg font-semibold', warn ? 'text-red-400' : 'text-slate-200')}>
          {value}{unit}
        </p>
      </div>
    </div>
  );
}

export default function Analytics() {
  const [alertSummary, setAlertSummary] = useState<AlertSummary[]>([]);
  const [health, setHealth] = useState<SystemHealth | null>(null);
  const [peopleCount, setPeopleCount] = useState({ entered_today: 0, exited_today: 0, currently_inside: 0 });
  const [loading, setLoading] = useState(true);
  const [heatmapData] = useState(generateMockHeatmap);

  useEffect(() => {
    Promise.all([
      analytics.alertSummary(7).then(({ data }) => setAlertSummary(data)),
      analytics.peopleCount().then(({ data }) => setPeopleCount(data)),
      systemApi.health().then(({ data }) => setHealth(data)).catch(() => {}),
    ]).finally(() => setLoading(false));

    const interval = setInterval(() => {
      analytics.peopleCount().then(({ data }) => setPeopleCount(data)).catch(() => {});
      systemApi.health().then(({ data }) => setHealth(data)).catch(() => {});
    }, 10000);

    return () => clearInterval(interval);
  }, []);

  const heatmapMax = Math.max(...heatmapData.flat());

  if (loading) {
    return (
      <div className="space-y-6 animate-fade-in">
        <h1 className="text-2xl font-bold text-white">Analytics</h1>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
          {[...Array(3)].map((_, i) => <StatCardSkeleton key={i} />)}
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6 animate-fade-in">
      <div>
        <h1 className="text-2xl font-bold text-white">Analytics</h1>
        <p className="text-sm text-slate-400 mt-1">Business intelligence and system health</p>
      </div>

      {/* People Count Stats */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <StatCard
          title="Currently Inside"
          value={peopleCount.currently_inside}
          icon={Users}
          color="blue"
        />
        <StatCard
          title="Entered Today"
          value={peopleCount.entered_today}
          icon={TrendingUp}
          color="emerald"
        />
        <StatCard
          title="Exited Today"
          value={peopleCount.exited_today}
          icon={Activity}
          color="amber"
        />
      </div>

      {/* Charts Row */}
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
        {/* Alert Summary Chart */}
        {alertSummary.length > 0 && (
          <Card variant="glass">
            <CardHeader>
              <CardTitle>Alert Summary (Last 7 Days)</CardTitle>
            </CardHeader>
            <CardContent>
              <ResponsiveContainer width="100%" height={260}>
                <BarChart data={alertSummary}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                  <XAxis
                    dataKey="alert_type"
                    stroke="#64748b"
                    fontSize={11}
                    tickFormatter={(v: string) => v.replace(/_/g, ' ')}
                  />
                  <YAxis stroke="#64748b" fontSize={11} />
                  <Tooltip
                    contentStyle={{
                      background: '#1e293b',
                      border: '1px solid #334155',
                      borderRadius: '8px',
                      fontSize: '12px',
                    }}
                    labelStyle={{ color: '#e2e8f0' }}
                  />
                  <Bar dataKey="count" fill="#3b82f6" radius={[6, 6, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </CardContent>
          </Card>
        )}

        {/* Traffic Heatmap */}
        <Card variant="glass">
          <CardHeader>
            <CardTitle>Traffic Heatmap (Weekly Pattern)</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="space-y-1">
              {/* Hour labels */}
              <div className="flex gap-0.5 ml-10">
                {heatmapHours.filter(h => h % 3 === 0).map(h => (
                  <div key={h} className="text-[9px] text-slate-500 text-center" style={{ width: `${100/8}%` }}>
                    {h.toString().padStart(2, '0')}
                  </div>
                ))}
              </div>
              {/* Grid */}
              {heatmapDays.map((day, dayIdx) => (
                <div key={day} className="flex items-center gap-1">
                  <span className="text-[10px] text-slate-500 w-8 text-right">{day}</span>
                  <div className="flex gap-0.5 flex-1">
                    {heatmapHours.map(hour => (
                      <div key={hour} className="flex-1">
                        <HeatmapCell value={heatmapData[dayIdx][hour]} max={heatmapMax} />
                      </div>
                    ))}
                  </div>
                </div>
              ))}
              {/* Legend */}
              <div className="flex items-center justify-end gap-1 mt-2">
                <span className="text-[9px] text-slate-500">Low</span>
                <div className="w-3 h-3 rounded-sm bg-slate-800/50" />
                <div className="w-3 h-3 rounded-sm bg-blue-900/40" />
                <div className="w-3 h-3 rounded-sm bg-blue-700/50" />
                <div className="w-3 h-3 rounded-sm bg-blue-500/60" />
                <div className="w-3 h-3 rounded-sm bg-blue-400/70" />
                <span className="text-[9px] text-slate-500">High</span>
              </div>
            </div>
          </CardContent>
        </Card>
      </div>

      {/* System Health */}
      {health && (
        <Card variant="glass">
          <CardHeader>
            <CardTitle>System Health</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
              <SystemGauge label="CPU" value={health.cpu_percent.toFixed(0)} icon={Cpu} warn={health.cpu_percent > 80} unit="%" />
              <SystemGauge label="Memory" value={health.memory_percent.toFixed(0)} icon={Activity} warn={health.memory_percent > 80} unit="%" />
              <SystemGauge label="Disk" value={health.disk_percent.toFixed(0)} icon={HardDrive} warn={health.disk_percent > 80} unit="%" />
              <SystemGauge label="GPU Temp" value={health.gpu_temp_c ? health.gpu_temp_c.toFixed(0) : 'N/A'} icon={Thermometer} warn={(health.gpu_temp_c || 0) > 80} unit={health.gpu_temp_c ? '°C' : ''} />
              <SystemGauge label="CPU Temp" value={health.cpu_temp_c ? health.cpu_temp_c.toFixed(0) : 'N/A'} icon={Thermometer} warn={(health.cpu_temp_c || 0) > 80} unit={health.cpu_temp_c ? '°C' : ''} />
              <SystemGauge label="Disk Used" value={health.disk_used_gb.toFixed(1)} icon={HardDrive} warn={false} unit=" GB" />
              <SystemGauge label="Uptime" value={formatUptime(health.uptime_seconds)} icon={Clock} warn={false} />
              <SystemGauge label="Mode" value={health.safe_mode ? 'SAFE' : 'Normal'} icon={Shield} warn={health.safe_mode} />
            </div>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
