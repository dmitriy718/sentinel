import { Link, useLocation } from 'react-router-dom';
import { useState, useEffect } from 'react';
import { cn } from '@/lib/utils';
import { StatusDot } from '@/components/ui/Badge';
import { SentinelLogo, HorizonFooter } from '@/components/ui/Logo';
import { auth, cameras as camerasApi, systemApi, type Camera } from '@/lib/api';
import {
  LayoutDashboard,
  Video,
  Bell,
  Activity,
  Search,
  Sparkles,
  ParkingCircle,
  BarChart3,
  Settings,
  ChevronLeft,
  ChevronRight,
  LogOut,
  Calculator,
  Flame,
  FileText,
  FileStack,
  Clock,
  Car,
  UserCheck,
  Keyboard,
  BookOpen,
} from 'lucide-react';

const navSections = [
  {
    label: 'Overview',
    items: [
      { path: '/', label: 'Dashboard', icon: LayoutDashboard },
      { path: '/live', label: 'Live View', icon: Video },
      { path: '/digest', label: 'Digest', icon: FileText, capability: 'digest' },
    ],
  },
  {
    label: 'Intelligence',
    items: [
      { path: '/early-warning', label: 'Early Warning', icon: Activity },
      { path: '/alerts', label: 'Alerts', icon: Bell },
      { path: '/incidents', label: 'Incidents', icon: FileStack },
      { path: '/search', label: 'Smart Search', icon: Search },
      { path: '/ai-search', label: 'AI Video Search', icon: Sparkles, capability: 'nl_search' },
      { path: '/analytics', label: 'Analytics', icon: BarChart3, capability: 'analytics' },
      { path: '/heatmap', label: 'Heat Map', icon: Flame, capability: 'heatmap' },
    ],
  },
  {
    label: 'Operations',
    items: [
      { path: '/parking', label: 'Parking', icon: ParkingCircle, capability: 'parking' },
      { path: '/alpr', label: 'License Plates', icon: Car, capability: 'alpr' },
      { path: '/people', label: 'People', icon: UserCheck },
      { path: '/schedules', label: 'Schedules', icon: Clock, capability: 'schedules' },
      { path: '/hotkeys', label: 'Hotkey Profiles', icon: Keyboard },
      { path: '/roi', label: 'ROI Calculator', icon: Calculator },
    ],
  },
  {
    label: 'System',
    items: [
      { path: '/settings', label: 'Settings', icon: Settings },
      { path: '/knowledge-base', label: 'Knowledge Base', icon: BookOpen },
    ],
  },
];

interface SidebarProps {
  collapsed: boolean;
  onToggle: () => void;
}

export default function Sidebar({ collapsed, onToggle }: SidebarProps) {
  const location = useLocation();
  const [cameraList, setCameraList] = useState<Camera[]>([]);
  const [availableCapabilities, setAvailableCapabilities] = useState<Set<string>>(
    new Set(['digest', 'analytics', 'schedules']),
  );

  useEffect(() => {
    camerasApi.list().then(({ data }) => setCameraList(data)).catch(() => {});
    systemApi.capabilities().then(({ data }) => {
      setAvailableCapabilities(
        new Set(data.capabilities.filter((item) => item.ready).map((item) => item.key)),
      );
    }).catch(() => {});
    const interval = setInterval(() => {
      camerasApi.list().then(({ data }) => setCameraList(data)).catch(() => {});
    }, 15000);
    return () => clearInterval(interval);
  }, []);

  const handleLogout = async () => {
    try {
      await auth.logout();
    } finally {
      window.location.href = '/login';
    }
  };

  const onlineCams = cameraList.filter(c => c.is_online).length;

  return (
    <aside
      className={cn(
        'fixed top-0 left-0 h-screen z-40 flex flex-col transition-all duration-300 ease-in-out',
        collapsed ? 'w-[68px]' : 'w-[252px]'
      )}
      style={{
        background: 'linear-gradient(180deg, #0f1623 0%, #0c111d 100%)',
        borderRight: '1px solid rgba(42, 53, 72, 0.5)',
      }}
    >
      {/* Logo */}
      <div className="h-[68px] flex items-center px-4 border-b" style={{ borderColor: 'rgba(42, 53, 72, 0.4)' }}>
        <SentinelLogo size={collapsed ? 'sm' : 'md'} showText={!collapsed} />
      </div>

      {/* Navigation */}
      <nav aria-label="Primary" className="flex-1 py-4 px-2.5 overflow-y-auto space-y-5">
        {navSections.map((section) => (
          <div key={section.label}>
            {!collapsed && (
              <p className="section-label px-3 mb-2">{section.label}</p>
            )}
            <div className="space-y-0.5">
              {section.items.filter(
                (item) =>
                  !('capability' in item) ||
                  (typeof item.capability === 'string' &&
                    availableCapabilities.has(item.capability)),
              ).map((item) => {
                const isActive = location.pathname === item.path;
                return (
                  <Link
                    key={item.path}
                    to={item.path}
                    className={cn(
                      'flex items-center gap-3 px-3 py-2.5 rounded-lg text-[13px] font-medium transition-all duration-200',
                      isActive
                        ? 'text-horizon-400'
                        : 'text-slate-400 hover:text-slate-200 hover:bg-white/[0.03]'
                    )}
                    style={isActive ? {
                      background: 'rgba(245, 158, 11, 0.08)',
                      boxShadow: 'inset 0 0 0 1px rgba(245, 158, 11, 0.12)',
                    } : {}}
                    title={collapsed ? item.label : undefined}
                    aria-label={collapsed ? item.label : undefined}
                  >
                    <item.icon className={cn(
                      'w-[18px] h-[18px] flex-shrink-0',
                      isActive ? 'text-horizon-400' : 'text-slate-500'
                    )} />
                    {!collapsed && <span className="truncate">{item.label}</span>}
                  </Link>
                );
              })}
            </div>
          </div>
        ))}
      </nav>

      {/* Camera Status */}
      {!collapsed && cameraList.length > 0 && (
        <div className="px-3 py-3 animate-fade-in" style={{ borderTop: '1px solid rgba(42, 53, 72, 0.4)' }}>
          <p className="section-label px-1 mb-2">
            Cameras <span className="text-horizon-500">{onlineCams}/{cameraList.length}</span>
          </p>
          <div className="space-y-1 max-h-28 overflow-y-auto">
            {cameraList.map((cam) => (
              <div key={cam.id} className="flex items-center gap-2 px-1 py-1 text-xs text-slate-400">
                <StatusDot status={cam.is_online ? 'online' : 'offline'} />
                <span className="truncate">{cam.name}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Bottom */}
      <div className="px-2.5 py-3 space-y-1" style={{ borderTop: '1px solid rgba(42, 53, 72, 0.4)' }}>
        <button
          type="button"
          onClick={handleLogout}
          className={cn(
            'flex items-center gap-3 px-3 py-2.5 rounded-lg text-[13px] font-medium w-full',
            'text-slate-400 hover:text-red-400 hover:bg-red-500/5 transition-all duration-200'
          )}
          title={collapsed ? 'Logout' : undefined}
          aria-label={collapsed ? 'Logout' : undefined}
        >
          <LogOut className="w-[18px] h-[18px] flex-shrink-0" />
          {!collapsed && <span>Logout</span>}
        </button>
        <button
          type="button"
          onClick={onToggle}
          aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
          className={cn(
            'flex items-center gap-3 px-3 py-2 rounded-lg text-[13px] w-full',
            'text-slate-400 hover:text-slate-200 hover:bg-white/[0.02] transition-all duration-200'
          )}
        >
          {collapsed ? (
            <ChevronRight className="w-[18px] h-[18px] flex-shrink-0" />
          ) : (
            <>
              <ChevronLeft className="w-[18px] h-[18px] flex-shrink-0" />
              <span>Collapse</span>
            </>
          )}
        </button>

        {/* Horizon Services footer */}
        {!collapsed && (
          <div className="pt-2">
            <HorizonFooter />
          </div>
        )}
      </div>
    </aside>
  );
}
