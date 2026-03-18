import { useEffect } from 'react';
import { useLocation } from 'react-router-dom';
import { initAnalytics, trackPageView } from '@/lib/analytics';

/**
 * Initializes analytics on mount and tracks page views on route changes.
 * Place inside <BrowserRouter> so useLocation() works.
 */
export function AnalyticsProvider({ children }: { children: React.ReactNode }) {
  const location = useLocation();

  // Initialize analytics once on mount
  useEffect(() => {
    initAnalytics();
  }, []);

  // Track page views on route changes
  useEffect(() => {
    trackPageView(location.pathname);
  }, [location.pathname]);

  return <>{children}</>;
}
