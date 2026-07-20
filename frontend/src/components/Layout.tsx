import { Outlet, Navigate } from 'react-router-dom';
import { useEffect, useState } from 'react';
import { cn } from '@/lib/utils';
import Sidebar from './Sidebar';
import MobileNav from './MobileNav';
import HotkeyToast from './HotkeyToast';
import { useHotkeyListener } from '@/hooks/useHotkeys';
import { auth } from '@/lib/api';

export default function Layout() {
  const [authState, setAuthState] = useState<'checking' | 'authenticated' | 'password-change' | 'anonymous'>('checking');
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const { notifications, dismissNotification } = useHotkeyListener();

  useEffect(() => {
    let active = true;
    auth.me()
      .then(({ data }) => {
        if (active) {
          setAuthState(data.password_change_required ? 'password-change' : 'authenticated');
        }
      })
      .catch(() => {
        if (active) setAuthState('anonymous');
      });
    return () => {
      active = false;
    };
  }, []);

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

  return (
    <div className="min-h-screen noise-bg" style={{ background: '#0c111d' }}>
      {/* Desktop Sidebar */}
      <div className="hidden md:block">
        <Sidebar collapsed={sidebarCollapsed} onToggle={() => setSidebarCollapsed(!sidebarCollapsed)} />
      </div>

      {/* Main Content */}
      <main
        className={cn(
          'min-h-screen transition-all duration-300 ease-in-out',
          'pb-20 md:pb-0',
          sidebarCollapsed ? 'md:ml-[68px]' : 'md:ml-[252px]'
        )}
      >
        <div className="px-4 md:px-6 lg:px-8 py-6 max-w-[1600px] mx-auto">
          <Outlet />
        </div>
      </main>

      {/* Mobile Bottom Nav */}
      <MobileNav />

      {/* Hotkey activation toasts */}
      <HotkeyToast notifications={notifications} onDismiss={dismissNotification} />
    </div>
  );
}
