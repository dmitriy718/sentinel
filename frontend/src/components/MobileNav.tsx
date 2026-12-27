import { useEffect, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { cn } from '@/lib/utils';
import { systemApi } from '@/lib/api';
import {
  LayoutDashboard,
  Video,
  Activity,
  Bell,
  Menu,
  X,
  BarChart3,
  Settings,
  BookOpen,
  FileText,
  FileStack,
  Search,
  Sparkles,
  Flame,
  ParkingCircle,
  Car,
  UserCheck,
  Clock,
  Keyboard,
  Calculator,
} from 'lucide-react';

const primaryItems = [
  { path: '/', label: 'Home', icon: LayoutDashboard },
  { path: '/live', label: 'Live', icon: Video },
  { path: '/early-warning', label: 'Patterns', icon: Activity },
  { path: '/alerts', label: 'Alerts', icon: Bell },
];

const moreItems = [
  { path: '/digest', label: 'Digest', icon: FileText, capability: 'digest' },
  { path: '/incidents', label: 'Incidents', icon: FileStack },
  { path: '/search', label: 'Smart Search', icon: Search },
  { path: '/ai-search', label: 'AI Video Search', icon: Sparkles, capability: 'nl_search' },
  { path: '/analytics', label: 'Analytics', icon: BarChart3, capability: 'analytics' },
  { path: '/heatmap', label: 'Heat Map', icon: Flame, capability: 'heatmap' },
  { path: '/parking', label: 'Parking', icon: ParkingCircle, capability: 'parking' },
  { path: '/alpr', label: 'License Plates', icon: Car, capability: 'alpr' },
  { path: '/people', label: 'People', icon: UserCheck },
  { path: '/schedules', label: 'Schedules', icon: Clock, capability: 'schedules' },
  { path: '/hotkeys', label: 'Hotkey Profiles', icon: Keyboard },
  { path: '/roi', label: 'ROI Calculator', icon: Calculator },
  { path: '/settings', label: 'Settings', icon: Settings },
  { path: '/knowledge-base', label: 'Knowledge Base', icon: BookOpen },
];

export default function MobileNav() {
  const location = useLocation();
  const [openForPath, setOpenForPath] = useState<string | null>(null);
  const moreOpen = openForPath === location.pathname;
  const setMoreOpen = (next: boolean) => setOpenForPath(next ? location.pathname : null);
  const [availableCapabilities, setAvailableCapabilities] = useState<Set<string>>(
    new Set(['digest', 'analytics', 'schedules']),
  );
  const moreBtnRef = useRef<HTMLButtonElement>(null);
  const closeBtnRef = useRef<HTMLButtonElement>(null);
  const wasOpenRef = useRef(false);

  useEffect(() => {
    let active = true;
    systemApi
      .capabilities()
      .then(({ data }) => {
        if (!active) return;
        setAvailableCapabilities(
          new Set(data.capabilities.filter((item) => item.ready).map((item) => item.key)),
        );
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!moreOpen) {
      if (wasOpenRef.current) {
        wasOpenRef.current = false;
        moreBtnRef.current?.focus();
      }
      return;
    }
    wasOpenRef.current = true;
    closeBtnRef.current?.focus();
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        setOpenForPath(null);
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.body.style.overflow = prevOverflow;
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [moreOpen]);

  const filteredMoreItems = moreItems.filter(
    (item) =>
      !('capability' in item) ||
      (typeof item.capability === 'string' && availableCapabilities.has(item.capability)),
  );
  const isMoreActive = filteredMoreItems.some((item) => location.pathname === item.path);

  return (
    <>
      {moreOpen && (
        <div
          className="fixed inset-0 z-50 md:hidden bg-black/60 backdrop-blur-sm flex items-end"
          onClick={(e) => {
            if (e.target === e.currentTarget) setMoreOpen(false);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-label="More navigation links"
            className="w-full max-h-[75vh] overflow-y-auto rounded-t-2xl border-t border-slate-700 bg-[#0f1623] px-4 pt-4 pb-6 shadow-2xl"
          >
            <div className="flex items-center justify-between mb-3 px-1">
              <h2 className="text-sm font-semibold text-slate-100">More</h2>
              <button
                ref={closeBtnRef}
                type="button"
                onClick={() => setMoreOpen(false)}
                aria-label="Close more navigation"
                className="p-2 rounded-lg text-slate-400 hover:text-white hover:bg-slate-800"
              >
                <X className="w-4 h-4" aria-hidden="true" />
              </button>
            </div>
            <div className="grid grid-cols-2 gap-2">
              {filteredMoreItems.map((item) => {
                const isActive = location.pathname === item.path;
                return (
                  <Link
                    key={item.path}
                    to={item.path}
                    aria-current={isActive ? 'page' : undefined}
                    onClick={() => setMoreOpen(false)}
                    className={cn(
                      'flex items-center gap-2.5 px-3 py-2.5 rounded-lg text-xs font-medium border transition-colors',
                      isActive
                        ? 'text-horizon-400 border-horizon-500/30 bg-horizon-500/10'
                        : 'text-slate-300 border-slate-800 bg-slate-900/60 hover:bg-slate-800',
                    )}
                  >
                    <item.icon className="w-4 h-4 shrink-0" aria-hidden="true" />
                    <span className="truncate">{item.label}</span>
                  </Link>
                );
              })}
            </div>
          </div>
        </div>
      )}

      <nav
        aria-label="Mobile primary"
        className="fixed bottom-0 left-0 right-0 z-40 md:hidden"
        style={{
          background: 'linear-gradient(180deg, rgba(12, 17, 29, 0.95) 0%, rgba(12, 17, 29, 0.99) 100%)',
          backdropFilter: 'blur(16px)',
          borderTop: '1px solid rgba(42, 53, 72, 0.4)',
        }}
      >
        <div className="grid grid-cols-5 items-center h-16 px-1">
          {primaryItems.map((item) => {
            const isActive = location.pathname === item.path;
            return (
              <Link
                key={item.path}
                to={item.path}
                aria-current={isActive ? 'page' : undefined}
                className={cn(
                  'flex flex-col items-center justify-center gap-1 px-1 py-1.5 rounded-lg transition-colors min-w-0',
                  isActive ? 'text-horizon-400' : 'text-slate-400 hover:text-slate-200',
                )}
              >
                <item.icon className="w-5 h-5 shrink-0" aria-hidden="true" />
                <span className="text-[10px] font-semibold font-display tracking-wide truncate max-w-full">
                  {item.label}
                </span>
              </Link>
            );
          })}
          <button
            ref={moreBtnRef}
            type="button"
            aria-expanded={moreOpen}
            aria-haspopup="dialog"
            onClick={() => setOpenForPath((prev) => (prev === location.pathname ? null : location.pathname))}
            className={cn(
              'flex flex-col items-center justify-center gap-1 px-1 py-1.5 rounded-lg transition-colors min-w-0',
              moreOpen || isMoreActive ? 'text-horizon-400' : 'text-slate-400 hover:text-slate-200',
            )}
          >
            <Menu className="w-5 h-5 shrink-0" aria-hidden="true" />
            <span className="text-[10px] font-semibold font-display tracking-wide truncate max-w-full">
              More
            </span>
          </button>
        </div>
      </nav>
    </>
  );
}
