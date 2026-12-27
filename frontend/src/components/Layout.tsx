import { Outlet, Navigate, useLocation } from 'react-router-dom';
import { useEffect, useState } from 'react';
import { LogOut } from 'lucide-react';
import { cn } from '@/lib/utils';
import { SentinelLogo } from '@/components/ui/Logo';
import Sidebar from './Sidebar';
import MobileNav from './MobileNav';
import HotkeyToast from './HotkeyToast';
import { FootageChangeNotifier } from './FootageChangeNotifier';
import { useHotkeyListener } from '@/hooks/useHotkeys';
import {
  auth,
  cameras as camerasApi,
  onboarding,
  purgeLegacyLocalStorageTokens,
  SETUP_DISMISSED_EVENT,
} from '@/lib/api';

export default function Layout() {
  const [authState, setAuthState] = useState<'checking' | 'authenticated' | 'password-change' | 'anonymous'>('checking');
  const [userRole, setUserRole] = useState<string>('viewer');
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const { notifications, dismissNotification } = useHotkeyListener();
  const location = useLocation();
  const [needsSetup, setNeedsSetup] = useState(false);

  useEffect(() => {
    purgeLegacyLocalStorageTokens();
    const handleDismiss = () => setNeedsSetup(false);
    window.addEventListener(SETUP_DISMISSED_EVENT, handleDismiss);
    return () => window.removeEventListener(SETUP_DISMISSED_EVENT, handleDismiss);
  }, []);

  useEffect(() => {
    if (authState !== 'authenticated') return;
    let lastRefreshAt = Date.now();
    const REFRESH_INTERVAL_MS = 600_000;
    const VISIBILITY_MIN_ELAPSED_MS = 300_000;

    const runRefresh = () => {
      lastRefreshAt = Date.now();
      void auth.refresh().catch(() => {});
    };

    const timer = window.setInterval(runRefresh, REFRESH_INTERVAL_MS);
    const onVisibilityChange = () => {
      if (
        document.visibilityState === 'visible'
        && Date.now() - lastRefreshAt > VISIBILITY_MIN_ELAPSED_MS
      ) {
        runRefresh();
      }
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [authState]);

  useEffect(() => {
    let active = true;
    auth.me()
      .then(({ data }) => {
        if (active) {
          setUserRole(data.role || 'viewer');
          setAuthState(data.password_change_required ? 'password-change' : 'authenticated');
        }
        // First run: owners and admins of a tenant with no cameras get the
        // setup wizard until it is completed or dismissed for this session.
        if (
          !data.password_change_required
          && (data.role === 'owner' || data.role === 'admin')
          && !sessionStorage.getItem('sentinel-setup-dismissed')
        ) {
          Promise.all([onboarding.status(), camerasApi.list()])
            .then(([status, cams]) => {
              if (active && !status.data.is_completed && cams.data.length === 0) setNeedsSetup(true);
            })
            .catch(() => {});
        }
      })
      .catch(() => {
        if (active) setAuthState('anonymous');
      });
    return () => {
      active = false;
    };
  }, []);

  const handleMobileLogout = async () => {
    try {
      await auth.logout();
    } finally {
      window.location.href = '/login';
    }
  };

  if (authState === 'checking') {
    return (
      <div className="min-h-screen flex items-center justify-center bg-slate-950 text-slate-400">
        Verifying session...
      </div>
    );
  }

  if (authState === 'anonymous') {
    return <Navigate to="/login" replace />;
  }
  if (authState === 'password-change') {
    return <Navigate to="/change-password" replace />;
  }
  const setupDismissed =
    typeof window !== 'undefined' && Boolean(sessionStorage.getItem('sentinel-setup-dismissed'));
  if (needsSetup && !setupDismissed && location.pathname !== '/setup') {
    return <Navigate to="/setup" replace />;
  }

  return (
    <div className="min-h-screen noise-bg" style={{ background: '#0c111d' }}>
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-[100] focus:rounded-lg focus:bg-amber-500 focus:px-4 focus:py-2 focus:text-sm focus:font-semibold focus:text-slate-950 focus:shadow-lg"
      >
        Skip to main content
      </a>
      <FootageChangeNotifier userRole={userRole} />
      {/* Mobile Top Header */}
      <header className="md:hidden sticky top-0 z-40 flex items-center justify-between px-4 py-3 bg-slate-900/90 backdrop-blur-md border-b border-slate-800/80">
        <SentinelLogo size="sm" showText={true} />
        <button
          onClick={handleMobileLogout}
          className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium text-slate-400 hover:text-red-400 hover:bg-red-500/10 transition-colors"
          title="Logout"
        >
          <LogOut className="w-4 h-4" />
          <span>Logout</span>
        </button>
      </header>

      {/* Desktop Sidebar */}
      <div className="hidden md:block">
        <Sidebar collapsed={sidebarCollapsed} onToggle={() => setSidebarCollapsed(!sidebarCollapsed)} />
      </div>

      {/* Main Content */}
      <main
        id="main-content"
        tabIndex={-1}
        className={cn(
          'min-h-screen transition-all duration-300 ease-in-out focus:outline-none',
          'pb-20 md:pb-0',
          sidebarCollapsed ? 'md:ml-[68px]' : 'md:ml-[252px]'
        )}
      >
        <div className="px-4 md:px-6 lg:px-8 py-6 max-w-[1600px] mx-auto">
          <Outlet context={{ clearNeedsSetup: () => setNeedsSetup(false) }} />
        </div>
      </main>

      {/* Mobile Bottom Nav */}
      <MobileNav />

      {/* Hotkey activation toasts */}
      <HotkeyToast notifications={notifications} onDismiss={dismissNotification} />
    </div>
  );
}
