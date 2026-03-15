import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Users, Bell, Video, ParkingCircle, ArrowRight, AlertTriangle } from 'lucide-react';
import { StatCard } from '@/components/ui/StatCard';
import { Badge, StatusDot } from '@/components/ui/Badge';
import { StatCardSkeleton, CameraFeedSkeleton } from '@/components/ui/Skeleton';
import { formatTimeAgo } from '@/lib/utils';
import { cameras as camerasApi, alerts as alertsApi, analytics, parking, type Camera, type Alert, type ParkingSummary } from '@/lib/api';
import { useStreamTicket, getStreamUrl } from '@/hooks/useStreamTicket';

export default function Dashboard() {
  const [cameraList, setCameraList] = useState<Camera[]>([]);
  const [alertList, setAlertList] = useState<Alert[]>([]);
  const [peopleCount, setPeopleCount] = useState({ entered_today: 0, exited_today: 0, currently_inside: 0 });
  const [parkingSummary, setParkingSummary] = useState<ParkingSummary | null>(null);
  const [streamErrors, setStreamErrors] = useState<Record<number, boolean>>({});
  const [loading, setLoading] = useState(true);
  const streamTicket = useStreamTicket();

  useEffect(() => {
    Promise.all([
      camerasApi.list().then(({ data }) => setCameraList(data)),
      alertsApi.list({ limit: 5 }).then(({ data }) => setAlertList(data)),
      analytics.peopleCount().then(({ data }) => setPeopleCount(data)),
      parking.summary().then(({ data }) => setParkingSummary(data)).catch(() => {}),
    ]).finally(() => setLoading(false));

    const interval = setInterval(() => {
      analytics.peopleCount().then(({ data }) => setPeopleCount(data)).catch(() => {});
      alertsApi.list({ limit: 5 }).then(({ data }) => setAlertList(data)).catch(() => {});
    }, 10000);

    return () => clearInterval(interval);
  }, []);

  const onlineCameras = cameraList.filter(c => c.is_online).length;

  const severityBadge = (severity: string) => {
    const map: Record<string, 'critical' | 'high' | 'medium' | 'low' | 'info'> = {
      critical: 'critical', high: 'high', medium: 'medium', low: 'low',
    };
    return map[severity] || 'info';
  };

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

  return (
    <div className="space-y-6 animate-fade-in">
      {/* Header */}
      <div>
        <h1 className="text-2xl font-bold text-white">Dashboard</h1>
        <p className="text-sm text-slate-400 mt-1">System overview and real-time monitoring</p>
      </div>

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
          value={alertList.length}
          icon={Bell}
          color={alertList.some(a => a.severity === 'critical') ? 'red' : 'cyan'}
          subtitle={alertList.filter(a => a.status === 'new').length + ' unreviewed'}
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
      </div>

      {/* Camera Grid + Alerts */}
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
                  to="/live"
                  className="glass-card-hover overflow-hidden group"
                >
                  <div className="aspect-video bg-slate-800/80 flex items-center justify-center relative">
                    {streamErrors[cam.id] ? (
                      <div className="text-center">
                        <Video className="w-8 h-8 text-slate-600 mx-auto mb-2" />
                        <p className="text-slate-500 text-sm">Stream unavailable</p>
                      </div>
                    ) : (
                      <img
                        src={getStreamUrl(cam.id, streamTicket)}
                        alt={`${cam.name} live feed`}
                        className="w-full h-full object-contain"
                        onError={() => setStreamErrors(prev => ({ ...prev, [cam.id]: true }))}
                      />
                    )}
                    {/* Overlay gradient */}
                    <div className="absolute inset-0 bg-gradient-to-t from-black/50 to-transparent opacity-0 group-hover:opacity-100 transition-opacity" />
                  </div>
                  <div className="px-4 py-3 flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <StatusDot status={!streamErrors[cam.id] ? 'online' : 'offline'} />
                      <span className="text-sm font-medium text-slate-200">{cam.name}</span>
                    </div>
                    <Badge variant={!streamErrors[cam.id] ? 'live' : 'offline'}>
                      {!streamErrors[cam.id] ? 'Live' : 'Offline'}
                    </Badge>
                  </div>
                </Link>
              ))}
            </div>
          )}
        </div>

        {/* Recent Alerts */}
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-300 uppercase tracking-wider">Recent Alerts</h2>
            <Link to="/alerts" className="flex items-center gap-1 text-xs text-horizon-400 hover:text-horizon-300 transition-colors">
              View All <ArrowRight className="w-3 h-3" />
            </Link>
          </div>
          {alertList.length === 0 ? (
            <div className="glass-card p-8 text-center">
              <Bell className="w-8 h-8 text-slate-600 mx-auto mb-2" />
              <p className="text-slate-400 text-sm">No recent alerts</p>
            </div>
          ) : (
            <div className="space-y-2">
              {alertList.map((alert, i) => (
                <Link
                  key={alert.id}
                  to="/alerts"
                  className="glass-card-hover p-4 block"
                  style={{ animationDelay: `${i * 50}ms` }}
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex items-center gap-2 min-w-0">
                      <AlertTriangle className="w-4 h-4 text-slate-500 flex-shrink-0" />
                      <span className="text-sm font-medium text-slate-200 truncate">
                        {alert.alert_type.replace(/_/g, ' ')}
                      </span>
                    </div>
                    <Badge variant={severityBadge(alert.severity)}>
                      {alert.severity}
                    </Badge>
                  </div>
                  <div className="mt-2 flex items-center gap-3 text-xs text-slate-500">
                    <span>Camera {alert.camera_id}</span>
                    <span>{formatTimeAgo(alert.created_at)}</span>
                    <span>{(alert.confidence * 100).toFixed(0)}% conf</span>
                  </div>
                </Link>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
