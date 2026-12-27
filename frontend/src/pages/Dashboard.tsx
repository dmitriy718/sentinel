import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Users, Bell, Video, ParkingCircle, ArrowRight, AlertTriangle,
  Wifi, Database, Server, Activity, Shield, TrendingUp, TrendingDown,
} from 'lucide-react';
import { StatCard } from '@/components/ui/StatCard';
import { Badge, StatusDot } from '@/components/ui/Badge';
import StageBadge from '@/components/patterns/StageBadge';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { StatCardSkeleton, CameraFeedSkeleton } from '@/components/ui/Skeleton';
import {
  formatAlertScore,
  formatAlertTypeLabel,
  isPatternAlertType,
  patternStageForAlert,
} from '@/lib/patterns';
import { cn, formatTimeAgo } from '@/lib/utils';
import {
  cameras as camerasApi,
  alerts as alertsApi,
  analytics,
  parking,
  systemApi,
  type Camera,
  type Alert,
  type ParkingSummary,
  type SystemHealth,
} from '@/lib/api';
import AIVisionPlayer from '@/components/live/AIVisionPlayer';
import type { HudToggles } from '@/components/live/LiveHUD';
import { useReducedMotion } from '@/hooks/useReducedMotion';
import { useStreamConfig } from '@/hooks/useStreamConfig';
import type { ConnectionStatus } from '@/lib/live/liveConnection';

type ReadinessData = Awaited<ReturnType<typeof systemApi.readiness>>['data'];

function SystemHealthPanel({
  health,
  readiness,
  onlineCameras,
  totalCameras,
}: {
  health: SystemHealth | null;
  readiness: ReadinessData | null;
  onlineCameras: number;
  totalCameras: number;
}) {
  const apiStatus = health ? (health.safe_mode ? 'degraded' : 'healthy') : 'down';
  const cameraStatus =
    totalCameras === 0
      ? 'neutral'
      : onlineCameras === totalCameras
        ? 'healthy'
        : onlineCameras > 0
          ? 'degraded'
          : 'down';

  const statusColor = (s: string) =>
    s === 'healthy'
      ? 'bg-emerald-400'
      : s === 'degraded'
        ? 'bg-amber-400'
        : s === 'down'
          ? 'bg-red-400'
          : 'bg-slate-500';

  const statusLabel = (s: string) =>
    s === 'healthy'
      ? 'Healthy'
      : s === 'degraded'
        ? 'Degraded'
        : s === 'down'
          ? 'Down'
          : 'N/A';

  const redisCheck = readiness?.checks.find((c) => c.key === 'redis');
  const gpuCheck = readiness?.checks.find((c) => c.key === 'gpu');
  const redisStatus = redisCheck ? (redisCheck.ready ? 'healthy' : 'down') : (health ? 'healthy' : 'down');
  const edgeStatus = gpuCheck ? (gpuCheck.ready ? 'healthy' : 'degraded') : apiStatus;
  const allOperational = Boolean(health && !health.safe_mode && (readiness ? readiness.ready : true));

  return (
    <Card variant="glass">
      <CardHeader className="flex flex-row items-center justify-between">
        <CardTitle className="flex items-center gap-2">
          <Shield className={cn('w-4 h-4', allOperational ? 'text-emerald-400' : 'text-amber-400')} />
          System Health
        </CardTitle>
        {health && (
          <span
            className={cn(
              'text-[10px] uppercase tracking-widest font-semibold',
              allOperational ? 'text-emerald-400' : 'text-amber-400',
            )}
          >
            {allOperational ? 'All Systems Operational' : 'Setup / Readiness Attention'}
          </span>
        )}
      </CardHeader>
      <CardContent>
        <div className="space-y-3">
          {/* API Status */}
          <div className="flex items-center justify-between group hover:bg-slate-800/30 rounded-lg px-3 py-2.5 -mx-3 transition-colors">
            <div className="flex items-center gap-3">
              <div className="p-1.5 rounded-md bg-blue-500/10">
                <Server className="w-3.5 h-3.5 text-blue-400" />
              </div>
              <span className="text-sm text-slate-300">Sentinel API</span>
            </div>
            <div className="flex items-center gap-2">
              <span className={`inline-block w-2 h-2 rounded-full ${statusColor(apiStatus)} ${apiStatus === 'healthy' ? 'animate-pulse' : ''}`} />
              <span className="text-xs text-slate-400">{statusLabel(apiStatus)}</span>
            </div>
          </div>

          {/* Camera Status */}
          <div className="flex items-center justify-between group hover:bg-slate-800/30 rounded-lg px-3 py-2.5 -mx-3 transition-colors">
            <div className="flex items-center gap-3">
              <div className="p-1.5 rounded-md bg-cyan-500/10">
                <Video className="w-3.5 h-3.5 text-cyan-400" />
              </div>
              <span className="text-sm text-slate-300">Cameras</span>
            </div>
            <div className="flex items-center gap-2">
              <span className={`inline-block w-2 h-2 rounded-full ${statusColor(cameraStatus)}`} />
              <span className="text-xs text-slate-400">
                {totalCameras === 0 ? 'None configured' : `${onlineCameras} / ${totalCameras} online`}
              </span>
            </div>
          </div>

          {/* Redis Status */}
          <div className="flex items-center justify-between group hover:bg-slate-800/30 rounded-lg px-3 py-2.5 -mx-3 transition-colors">
            <div className="flex items-center gap-3">
              <div className="p-1.5 rounded-md bg-red-500/10">
                <Database className="w-3.5 h-3.5 text-red-400" />
              </div>
              <span className="text-sm text-slate-300">Redis Queue</span>
            </div>
            <div className="flex items-center gap-2">
              <span className={`inline-block w-2 h-2 rounded-full ${statusColor(redisStatus)} ${redisStatus === 'healthy' ? 'animate-pulse' : ''}`} />
              <span className="text-xs text-slate-400">{redisCheck?.detail ?? statusLabel(redisStatus)}</span>
            </div>
          </div>

          {/* Edge GPU */}
          <div className="flex items-center justify-between group hover:bg-slate-800/30 rounded-lg px-3 py-2.5 -mx-3 transition-colors">
            <div className="flex items-center gap-3">
              <div className="p-1.5 rounded-md bg-violet-500/10">
                <Wifi className="w-3.5 h-3.5 text-violet-400" />
              </div>
              <span className="text-sm text-slate-300">Edge Processing</span>
            </div>
            <div className="flex items-center gap-2">
              <span className={`inline-block w-2 h-2 rounded-full ${statusColor(edgeStatus)} ${edgeStatus === 'healthy' ? 'animate-pulse' : ''}`} />
              <span className="text-xs text-slate-400">{gpuCheck ? (gpuCheck.ready ? 'GPU Ready' : 'GPU Paused') : 'Local'}</span>
            </div>
          </div>

          {/* Resource bars */}
          {health && (
            <div className="pt-2 mt-1 border-t border-slate-800/50 space-y-2.5">
              <ResourceBar label="CPU" value={health.cpu_percent} />
              <ResourceBar label="Memory" value={health.memory_percent} />
              <ResourceBar label="Disk" value={health.disk_percent} />
            </div>
          )}
        </div>
      </CardContent>
    </Card>
  );
}

function ResourceBar({ label, value }: { label: string; value: number }) {
  const color =
    value > 80
      ? 'bg-red-500'
      : value > 60
        ? 'bg-amber-500'
        : 'bg-emerald-500';

  return (
    <div className="flex items-center gap-3">
      <span className="text-[11px] text-slate-500 w-12">{label}</span>
      <div className="flex-1 h-1.5 bg-slate-800 rounded-full overflow-hidden">
        <div
          className={`h-full rounded-full transition-all duration-700 ${color}`}
          style={{ width: `${Math.min(value, 100)}%` }}
        />
      </div>
      <span className="text-[11px] text-slate-400 w-8 text-right">{value.toFixed(0)}%</span>
    </div>
  );
}

function RecentActivityFeed({
  alertList,
  cameraList,
}: {
  alertList: Alert[];
  cameraList: Camera[];
}) {
  const cameraMap = new Map(cameraList.map(c => [c.id, c.name]));

  const severityIcon = (severity: string) => {
    switch (severity) {
      case 'critical':
        return <AlertTriangle className="w-3.5 h-3.5 text-red-400" />;
      case 'high':
        return <AlertTriangle className="w-3.5 h-3.5 text-orange-400" />;
      case 'medium':
        return <Bell className="w-3.5 h-3.5 text-amber-400" />;
      default:
        return <Activity className="w-3.5 h-3.5 text-blue-400" />;
    }
  };

  const severityBadge = (severity: string) => {
    const map: Record<string, 'critical' | 'high' | 'medium' | 'low' | 'info'> = {
      critical: 'critical',
      high: 'high',
      medium: 'medium',
      low: 'low',
    };
    return map[severity] || 'info';
  };

  return (
    <Card variant="glass">
      <CardHeader className="flex flex-row items-center justify-between">
        <CardTitle className="flex items-center gap-2">
          <Activity className="w-4 h-4 text-cyan-400" />
          Recent Activity
        </CardTitle>
        <Link
          to="/alerts"
          className="flex items-center gap-1 text-xs text-horizon-400 hover:text-horizon-300 transition-colors"
        >
          View All <ArrowRight className="w-3 h-3" />
        </Link>
      </CardHeader>
      <CardContent className="p-0">
        {alertList.length === 0 ? (
          <div className="px-5 py-8 text-center">
            <Shield className="w-8 h-8 text-emerald-500/30 mx-auto mb-2" />
            <p className="text-sm text-slate-400">All clear -- no recent alerts</p>
          </div>
        ) : (
          <div className="divide-y divide-slate-800/50">
            {alertList.map((alert, i) => {
              const patStage = patternStageForAlert(alert);
              const isPattern = isPatternAlertType(alert.alert_type);
              return (
                <Link
                  key={alert.id}
                  to={alert.camera_id != null ? `/alerts?camera_id=${alert.camera_id}` : '/alerts'}
                  className="flex items-center gap-3 px-5 py-3 hover:bg-slate-800/30 transition-colors group"
                  style={{ animationDelay: `${i * 60}ms` }}
                >
                  <div className="flex-shrink-0 p-1.5 rounded-md bg-slate-800/60 group-hover:bg-slate-700/60 transition-colors">
                    {patStage === 'welfare' ? (
                      <Activity className="w-3.5 h-3.5 text-teal-300" />
                    ) : (
                      severityIcon(alert.severity)
                    )}
                  </div>
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2">
                      <span className={cn('text-sm font-medium text-slate-200 truncate', !isPattern && 'capitalize')}>
                        {formatAlertTypeLabel(alert.alert_type)}
                      </span>
                      {patStage ? (
                        <StageBadge stage={patStage} size="xs" />
                      ) : (
                        <Badge variant={severityBadge(alert.severity)}>
                          {alert.severity}
                        </Badge>
                      )}
                    </div>
                    <div className="flex items-center gap-2 mt-0.5">
                      <span className="text-[11px] text-slate-400">
                        {alert.camera_id === null
                          ? 'System'
                          : cameraMap.get(alert.camera_id) || `Camera ${alert.camera_id}`}
                      </span>
                      <span className="text-[11px] text-slate-600">|</span>
                      <span className="text-[11px] text-slate-400">
                        {formatTimeAgo(alert.created_at)}
                      </span>
                      <span className="text-[11px] text-slate-600">|</span>
                      <span className="text-[11px] text-slate-400">
                        {formatAlertScore(alert)}
                      </span>
                    </div>
                  </div>
                  <ArrowRight className="w-3.5 h-3.5 text-slate-500 group-hover:text-slate-300 transition-colors flex-shrink-0" />
                </Link>
              );
            })}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

const PREVIEW_TOGGLES: HudToggles = { boxes: true, trails: false, faces: true, zones: false, hud: false };

/** Compact AI Vision preview: calm Guard overlay, no controls. */
function DashboardCameraPreview({
  camera,
  onStatus,
}: {
  camera: Camera;
  onStatus: (status: ConnectionStatus) => void;
}) {
  const reducedMotion = useReducedMotion();
  const streamConfig = useStreamConfig();
  return (
    <AIVisionPlayer
      cameraId={camera.id}
      cameraName={camera.name}
      zones={[]}
      mode="guard"
      allowedModes={['guard']}
      toggles={PREVIEW_TOGGLES}
      onToggle={() => undefined}
      reducedMotion={reducedMotion}
      compact
      className="h-full w-full"
      onStatusChange={onStatus}
      whepEnabled={streamConfig.whep_enabled}
      whepIceServers={streamConfig.whep_ice_servers}
      whepPath={streamConfig.whep_path}
    />
  );
}


export default function Dashboard() {
  const [cameraList, setCameraList] = useState<Camera[]>([]);
  const [alertList, setAlertList] = useState<Alert[]>([]);
  const [peopleCount, setPeopleCount] = useState({ entered_today: 0, exited_today: 0, currently_inside: 0 });
  const [parkingSummary, setParkingSummary] = useState<ParkingSummary | null>(null);
  const [health, setHealth] = useState<SystemHealth | null>(null);
  const [readiness, setReadiness] = useState<ReadinessData | null>(null);
  const [alertCounts, setAlertCounts] = useState({
    alerts_today: 0,
    unreviewed_alerts: 0,
    critical_alerts_today: 0,
  });
  const [streamStatus, setStreamStatus] = useState<Record<number, ConnectionStatus>>({});
  const isLive = (cameraId: number) => (streamStatus[cameraId] ?? 'connecting') === 'live';
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    let failed = false;
    const markFailed = () => {
      failed = true;
    };
    Promise.all([
      camerasApi.list().then(({ data }) => setCameraList(data)).catch(markFailed),
      alertsApi.list({ limit: 5 }).then(({ data }) => setAlertList(data)).catch(markFailed),
      analytics.peopleCount().then(({ data }) => setPeopleCount(data)).catch(markFailed),
      systemApi
        .capabilities()
        .then(({ data }) => {
          const parkingReady = Boolean(
            data.capabilities.find((item) => item.key === 'parking')?.ready,
          );
          if (!parkingReady) return;
          return parking
            .summary()
            .then(({ data: summary }) => {
              if (active) setParkingSummary(summary);
            })
            .catch(() => {});
        })
        .catch(() => {}),
      systemApi.health().then(({ data }) => setHealth(data)).catch(() => {}),
      systemApi.readiness().then(({ data }) => setReadiness(data)).catch(() => {}),
      analytics.dashboardSummary().then(({ data }) => setAlertCounts(data)).catch(markFailed),
    ]).finally(() => {
      if (failed) setLoadError('Some dashboard metrics could not be loaded. Retrying automatically.');
      setLoading(false);
    });

    const interval = setInterval(() => {
      analytics.peopleCount().then(({ data }) => setPeopleCount(data)).catch(() => {});
      alertsApi.list({ limit: 5 }).then(({ data }) => setAlertList(data)).catch(() => {});
      systemApi.health().then(({ data }) => setHealth(data)).catch(() => {});
      systemApi.readiness().then(({ data }) => setReadiness(data)).catch(() => {});
      analytics.dashboardSummary().then(({ data }) => setAlertCounts(data)).catch(() => {});
    }, 10000);

    return () => {
      active = false;
      clearInterval(interval);
    };
  }, []);

  const onlineCameras = cameraList.filter(c => c.is_online).length;

  if (loading) {
    return (
      <div className="space-y-6 animate-fade-in">
        <div>
          <h1 className="text-2xl font-bold text-white">Dashboard</h1>
          <p className="text-sm text-slate-400 mt-1">Loading system overview...</p>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          {[...Array(4)].map((_, i) => <StatCardSkeleton key={i} />)}
        </div>
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {[...Array(4)].map((_, i) => <CameraFeedSkeleton key={i} />)}
        </div>
      </div>
    );
  }

  const alertsToday = alertCounts.alerts_today;
  const unreviewedAlerts = alertCounts.unreviewed_alerts;
  const hasCritical = alertCounts.critical_alerts_today > 0;

  return (
    <div className="space-y-6 animate-fade-in">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-white">Dashboard</h1>
          <p className="text-sm text-slate-400 mt-1">System overview and real-time monitoring</p>
        </div>
        <div className="hidden sm:flex items-center gap-2 text-xs text-slate-500">
          <span className="inline-block w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
          Live -- updates every 10s
        </div>
      </div>

      {loadError && (
        <div
          role="alert"
          className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-200 flex items-center gap-2"
        >
          <AlertTriangle className="w-4 h-4 shrink-0" aria-hidden="true" />
          <span>{loadError}</span>
        </div>
      )}

      {/* Stat Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <StatCard
          title="People Inside"
          value={peopleCount.currently_inside}
          icon={Users}
          color="amber"
          subtitle={`${peopleCount.entered_today} entered today`}
        />
        <StatCard
          title="Alerts Today"
          value={alertsToday}
          icon={Bell}
          color={hasCritical ? 'red' : 'cyan'}
          subtitle={`${unreviewedAlerts} unreviewed`}
        />
        <StatCard
          title="Cameras Online"
          value={onlineCameras}
          icon={Video}
          color="emerald"
          subtitle={`${cameraList.length} total configured`}
        />
        {parkingSummary && (
          <StatCard
            title="Parking Available"
            value={parkingSummary.available}
            icon={ParkingCircle}
            color="violet"
            subtitle={`${parkingSummary.total_spots} total spots`}
          />
        )}
        {!parkingSummary && (
          <StatCard
            title="Exited Today"
            value={peopleCount.exited_today}
            icon={TrendingDown}
            color="slate"
            subtitle="People who left"
          />
        )}
      </div>

      {/* Main Content: Camera Feeds + System Health / Activity */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
        {/* Camera Feeds */}
        <div className="xl:col-span-2 space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-300 uppercase tracking-wider">Camera Feeds</h2>
            <Link to="/live" className="flex items-center gap-1 text-xs text-horizon-400 hover:text-horizon-300 transition-colors">
              View All <ArrowRight className="w-3 h-3" />
            </Link>
          </div>
          {cameraList.length === 0 ? (
            <div className="glass-card p-12 text-center">
              <Video className="w-10 h-10 text-slate-600 mx-auto mb-3" />
              <p className="text-slate-400 font-medium">No cameras configured</p>
              <p className="text-slate-500 text-sm mt-1">Add cameras in Settings to start monitoring</p>
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {cameraList.slice(0, 4).map((cam) => (
                <Link
                  key={cam.id}
                  to={`/live?camera_id=${cam.id}`}
                  className="glass-card-hover overflow-hidden group"
                >
                  <div className="aspect-video bg-slate-800/80 flex items-center justify-center relative">
                    <DashboardCameraPreview
                      camera={cam}
                      onStatus={(status) => setStreamStatus((prev) => ({ ...prev, [cam.id]: status }))}
                    />
                    {/* Overlay gradient */}
                    <div className="absolute inset-0 bg-gradient-to-t from-black/50 to-transparent opacity-0 group-hover:opacity-100 transition-opacity duration-300" />
                  </div>
                  <div className="px-4 py-3 flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <StatusDot status={isLive(cam.id) ? 'online' : 'offline'} />
                      <span className="text-sm font-medium text-slate-200">{cam.name}</span>
                    </div>
                    <Badge variant={isLive(cam.id) ? 'live' : 'offline'}>
                      {isLive(cam.id) ? 'Live' : 'Offline'}
                    </Badge>
                  </div>
                </Link>
              ))}
            </div>
          )}
        </div>

        {/* Right Sidebar: System Health + Activity */}
        <div className="space-y-6">
          <SystemHealthPanel
            health={health}
            readiness={readiness}
            onlineCameras={onlineCameras}
            totalCameras={cameraList.length}
          />
          <RecentActivityFeed alertList={alertList} cameraList={cameraList} />
        </div>
      </div>

      {/* Quick Stats Bar */}
      {health && (
        <div className="glass-card p-4">
          <div className="flex items-center justify-between flex-wrap gap-4">
            <div className="flex items-center gap-6">
              <div className="flex items-center gap-2">
                <TrendingUp className="w-3.5 h-3.5 text-emerald-400" />
                <span className="text-xs text-slate-400">
                  CPU <span className="text-slate-200 font-medium">{health.cpu_percent.toFixed(0)}%</span>
                </span>
              </div>
              <div className="flex items-center gap-2">
                <Activity className="w-3.5 h-3.5 text-blue-400" />
                <span className="text-xs text-slate-400">
                  Memory <span className="text-slate-200 font-medium">{health.memory_percent.toFixed(0)}%</span>
                </span>
              </div>
              {health.gpu_temp_c != null && (
                <div className="flex items-center gap-2">
                  <Server className="w-3.5 h-3.5 text-violet-400" />
                  <span className="text-xs text-slate-400">
                    GPU <span className="text-slate-200 font-medium">{health.gpu_temp_c.toFixed(0)}°C</span>
                  </span>
                </div>
              )}
            </div>
            <Link
              to="/analytics"
              className="flex items-center gap-1 text-xs text-horizon-400 hover:text-horizon-300 transition-colors"
            >
              Full Analytics <ArrowRight className="w-3 h-3" />
            </Link>
          </div>
        </div>
      )}
    </div>
  );
}
