import { useEffect, useState, useCallback } from 'react';
import {
  BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer,
  PieChart, Pie, Cell,
} from 'recharts';
import {
  Activity, Cpu, HardDrive, Thermometer, Clock, Shield, Users, TrendingUp,
  Download, FileDown, CheckCircle, AlertTriangle,
} from 'lucide-react';
import { cn, formatUptime } from '@/lib/utils';
import { StatCard } from '@/components/ui/StatCard';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { StatCardSkeleton } from '@/components/ui/Skeleton';
import { formatAlertTypeLabel, patternStageForAlert } from '@/lib/patterns';
import api, { analytics, systemApi, alerts as alertsApi, type SystemHealth, type Alert } from '@/lib/api';
import { useOptionalToast } from '@/components/ToastContext';

interface AlertSummary {
  alert_type: string;
  count: number;
  last_seen: string | null;
}

// Professional color palette for charts
const CHART_COLORS = {
  bar: '#3b82f6',
  barHover: '#60a5fa',
  grid: '#1e293b',
  axis: '#64748b',
  tooltip: {
    bg: '#1e293b',
    border: '#334155',
  },
};

const SEVERITY_COLORS: Record<string, string> = {
  critical: '#ef4444',
  high: '#f97316',
  medium: '#eab308',
  low: '#3b82f6',
  welfare: '#14b8a6',
  info: '#64748b',
};

const SEVERITY_LABELS: Record<string, string> = {
  critical: 'Critical',
  high: 'High',
  medium: 'Medium',
  low: 'Low',
  welfare: 'Welfare check',
  info: 'Info',
};

const heatmapHours = Array.from({ length: 24 }, (_, i) => i);
const heatmapDays = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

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
      className={cn('w-full aspect-square rounded-sm transition-colors hover:ring-1 hover:ring-blue-400/30', bg)}
      title={`${value} detections`}
    />
  );
}

function SystemGauge({ label, value, icon: Icon, warn, unit }: {
  label: string; value: string; icon: typeof Cpu; warn: boolean; unit?: string;
}) {
  return (
    <div className={cn(
      'glass-card p-4 flex items-center gap-3 transition-all duration-200 hover:scale-[1.02]',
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

function SeverityDonutChart({ alerts }: { alerts: Alert[] }) {
  const severityCounts = alerts.reduce<Record<string, number>>((acc, alert) => {
    const patStage = patternStageForAlert(alert);
    const sev = patStage === 'welfare' ? 'welfare' : (alert.severity || 'info');
    acc[sev] = (acc[sev] || 0) + 1;
    return acc;
  }, {});

  const chartData = Object.entries(severityCounts)
    .map(([name, value]) => ({
      name: SEVERITY_LABELS[name] || name,
      value,
      color: SEVERITY_COLORS[name] || '#64748b',
    }))
    .sort((a, b) => b.value - a.value);

  if (chartData.length === 0) {
    return (
      <div className="flex items-center justify-center h-[260px]">
        <div className="text-center">
          <Shield className="w-10 h-10 text-emerald-500/20 mx-auto mb-2" />
          <p className="text-sm text-slate-500">No alert data</p>
        </div>
      </div>
    );
  }

  const total = chartData.reduce((sum, d) => sum + d.value, 0);

  return (
    <div className="flex items-center gap-4">
      <ResponsiveContainer width="55%" height={240}>
        <PieChart>
          <Pie
            data={chartData}
            cx="50%"
            cy="50%"
            innerRadius={55}
            outerRadius={85}
            paddingAngle={3}
            dataKey="value"
            stroke="none"
          >
            {chartData.map((entry, index) => (
              <Cell key={`cell-${index}`} fill={entry.color} />
            ))}
          </Pie>
          <Tooltip
            contentStyle={{
              background: CHART_COLORS.tooltip.bg,
              border: `1px solid ${CHART_COLORS.tooltip.border}`,
              borderRadius: '8px',
              fontSize: '12px',
            }}
            labelStyle={{ color: '#e2e8f0' }}
          />
        </PieChart>
      </ResponsiveContainer>
      <div className="flex-1 space-y-2">
        <p className="text-2xl font-bold text-white">{total}</p>
        <p className="text-xs text-slate-500 mb-3">Total Alerts</p>
        {chartData.map((entry) => (
          <div key={entry.name} className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <span
                className="w-2.5 h-2.5 rounded-full"
                style={{ backgroundColor: entry.color }}
              />
              <span className="text-xs text-slate-400">{entry.name}</span>
            </div>
            <div className="flex items-center gap-2">
              <span className="text-xs font-medium text-slate-300">{entry.value}</span>
              <span className="text-[10px] text-slate-600">
                ({total > 0 ? ((entry.value / total) * 100).toFixed(0) : 0}%)
              </span>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function ExportButton() {
  const [exporting, setExporting] = useState(false);
  const [done, setDone] = useState(false);
  const toast = useOptionalToast();

  const handleExport = useCallback(async () => {
    setExporting(true);
    setDone(false);
    try {
      const response = await api.get<Blob>('/alerts/export', {
        params: { format: 'csv' },
        responseType: 'blob',
      });
      const blob = response.data;
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `sentinel_alerts_${new Date().toISOString().split('T')[0]}.csv`;
      document.body.appendChild(a);
      a.click();
      window.URL.revokeObjectURL(url);
      document.body.removeChild(a);
      setDone(true);
      setTimeout(() => setDone(false), 2000);
    } catch {
      toast?.addToast('Unable to export CSV right now', 'error');
    } finally {
      setExporting(false);
    }
  }, [toast]);

  return (
    <button
      onClick={handleExport}
      disabled={exporting}
      className={cn(
        'flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs font-medium transition-all duration-200',
        done
          ? 'bg-emerald-500/15 text-emerald-400 border border-emerald-500/20'
          : 'bg-slate-800 text-slate-300 border border-slate-700 hover:bg-slate-700 hover:text-white hover:border-slate-600',
        exporting && 'opacity-60 cursor-wait'
      )}
    >
      {done ? (
        <>
          <CheckCircle className="w-3.5 h-3.5" />
          Exported
        </>
      ) : exporting ? (
        <>
          <FileDown className="w-3.5 h-3.5 animate-bounce" />
          Exporting...
        </>
      ) : (
        <>
          <Download className="w-3.5 h-3.5" />
          Export CSV
        </>
      )}
    </button>
  );
}

export default function Analytics() {
  const [alertSummary, setAlertSummary] = useState<AlertSummary[]>([]);
  const [recentAlerts, setRecentAlerts] = useState<Alert[]>([]);
  const [health, setHealth] = useState<SystemHealth | null>(null);
  const [peopleCount, setPeopleCount] = useState({ entered_today: 0, exited_today: 0, currently_inside: 0 });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [heatmapData, setHeatmapData] = useState<number[][]>(
    () => heatmapDays.map(() => heatmapHours.map(() => 0)),
  );

  useEffect(() => {
    Promise.all([
      analytics.alertSummary(7).then(({ data }) => setAlertSummary(data)),
      analytics.peopleCount().then(({ data }) => setPeopleCount(data)),
      systemApi.health().then(({ data }) => setHealth(data)).catch(() => {}),
      alertsApi.list({ limit: 50 }).then(({ data }) => setRecentAlerts(data)).catch(() => {}),
      analytics.activityHeatmap().then(({ data }) => setHeatmapData(data.counts)),
    ])
      .catch(() => {
        setError('Some analytics metrics could not be loaded. Refresh to try again.');
      })
      .finally(() => setLoading(false));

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
      {/* Header with export */}
      <div className="flex items-center justify-between flex-wrap gap-4">
        <div>
          <h1 className="text-2xl font-bold text-white">Analytics</h1>
          <p className="text-sm text-slate-400 mt-1">Business intelligence and system health</p>
        </div>
        <ExportButton />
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
          subtitle={`${peopleCount.exited_today} exited`}
        />
        <StatCard
          title="Exited Today"
          value={peopleCount.exited_today}
          icon={Activity}
          color="amber"
          subtitle={peopleCount.entered_today > 0
            ? `${((peopleCount.exited_today / peopleCount.entered_today) * 100).toFixed(0)}% turnover`
            : undefined
          }
        />
      </div>

      {/* Charts Row */}
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
        {/* Alert Summary Bar Chart */}
        <Card variant="glass">
          <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle>Alert Summary (Last 7 Days)</CardTitle>
            <span className="text-[10px] text-slate-500 uppercase tracking-wider">
              {alertSummary.reduce((sum, a) => sum + a.count, 0)} total
            </span>
          </CardHeader>
          <CardContent>
            {alertSummary.length > 0 ? (
              <ResponsiveContainer width="100%" height={260}>
                <BarChart data={alertSummary} barCategoryGap="20%">
                  <CartesianGrid strokeDasharray="3 3" stroke={CHART_COLORS.grid} vertical={false} />
                  <XAxis
                    dataKey="alert_type"
                    stroke={CHART_COLORS.axis}
                    fontSize={11}
                    tickFormatter={(v: string) => formatAlertTypeLabel(v)}
                    axisLine={false}
                    tickLine={false}
                  />
                  <YAxis
                    stroke={CHART_COLORS.axis}
                    fontSize={11}
                    axisLine={false}
                    tickLine={false}
                  />
                  <Tooltip
                    contentStyle={{
                      background: CHART_COLORS.tooltip.bg,
                      border: `1px solid ${CHART_COLORS.tooltip.border}`,
                      borderRadius: '8px',
                      fontSize: '12px',
                    }}
                    labelStyle={{ color: '#e2e8f0' }}
                    labelFormatter={(v) => formatAlertTypeLabel(String(v))}
                    cursor={{ fill: 'rgba(59, 130, 246, 0.05)' }}
                  />
                  <Bar
                    dataKey="count"
                    fill={CHART_COLORS.bar}
                    radius={[6, 6, 0, 0]}
                    maxBarSize={48}
                  />
                </BarChart>
              </ResponsiveContainer>
            ) : (
              <div className="flex items-center justify-center h-[260px]">
                <p className="text-sm text-slate-500">No alerts in the last 7 days</p>
              </div>
            )}
          </CardContent>
        </Card>

        {/* Alert Severity Breakdown Donut */}
        <Card variant="glass">
          <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle>Alert Severity Breakdown</CardTitle>
            <span className="text-[10px] text-slate-500 uppercase tracking-wider">
              Distribution
            </span>
          </CardHeader>
          <CardContent>
            <SeverityDonutChart alerts={recentAlerts} />
          </CardContent>
        </Card>
      </div>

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

      {/* System Health */}
      {health && (
        <Card variant="glass">
          <CardHeader className="flex flex-row items-center justify-between">
            <CardTitle>System Health</CardTitle>
            <div className="flex items-center gap-1.5">
              <span className="inline-block w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
              <span className="text-[10px] text-emerald-400 uppercase tracking-wider font-medium">Live</span>
            </div>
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
