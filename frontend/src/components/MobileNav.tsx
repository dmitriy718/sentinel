import { Link, useLocation } from 'react-router-dom';
import { cn } from '@/lib/utils';
import {
  LayoutDashboard,
  Video,
  Activity,
  Bell,
  BarChart3,
  Settings,
  BookOpen,
} from 'lucide-react';

const mobileNavItems = [
  { path: '/', label: 'Home', icon: LayoutDashboard },
  { path: '/live', label: 'Live', icon: Video },
  { path: '/early-warning', label: 'Patterns', icon: Activity },
  { path: '/alerts', label: 'Alerts', icon: Bell },
  { path: '/analytics', label: 'Stats', icon: BarChart3 },
  { path: '/settings', label: 'Settings', icon: Settings },
  { path: '/knowledge-base', label: 'Knowledge', icon: BookOpen },
];

export default function MobileNav() {
  const location = useLocation();

  return (
    <nav
      aria-label="Mobile primary"
      className="fixed bottom-0 left-0 right-0 z-50 md:hidden"
      style={{
        background: 'linear-gradient(180deg, rgba(12, 17, 29, 0.95) 0%, rgba(12, 17, 29, 0.99) 100%)',
        backdropFilter: 'blur(16px)',
        borderTop: '1px solid rgba(42, 53, 72, 0.4)',
      }}
    >
      <div className="flex items-center justify-around h-16 px-2">
        {mobileNavItems.map((item) => {
          const isActive = location.pathname === item.path;
          return (
            <Link
              key={item.path}
              to={item.path}
              className={cn(
                'flex flex-col items-center gap-1 px-2 py-1.5 rounded-lg transition-colors min-w-[52px]',
                isActive ? 'text-horizon-400' : 'text-slate-400 hover:text-slate-200'
              )}
            >
              <item.icon className="w-5 h-5" />
              <span className="text-[10px] font-semibold font-display tracking-wide">{item.label}</span>
            </Link>
          );
        })}
      </div>
    </nav>
  );
}
