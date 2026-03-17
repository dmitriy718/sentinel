import { Outlet, Navigate } from 'react-router-dom';
import { useState } from 'react';
import { cn } from '@/lib/utils';
import Sidebar from './Sidebar';
import MobileNav from './MobileNav';
import HotkeyToast from './HotkeyToast';
import { useHotkeyListener } from '@/hooks/useHotkeys';

export default function Layout() {
  const token = localStorage.getItem('token');
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const { notifications, dismissNotification } = useHotkeyListener();

  if (!token) {
    return <Navigate to="/login" replace />;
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
