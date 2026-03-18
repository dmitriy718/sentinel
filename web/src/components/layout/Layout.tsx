import { Outlet } from 'react-router-dom';
import { Nav } from './Nav';
import { Footer } from './Footer';
import { CookieBanner } from './CookieBanner';
import { ScrollToTop } from './ScrollToTop';
import { ErrorBoundary } from '@/components/ErrorBoundary';
import { ExitIntent } from '@/components/ExitIntent';
import { MobileStickyCta } from '@/components/MobileStickyCta';

export function Layout() {
  return (
    <>
      <ScrollToTop />
      <Nav />
      <ErrorBoundary>
        <main className="min-h-screen">
          <Outlet />
        </main>
      </ErrorBoundary>
      <Footer />
      <CookieBanner />
      <ExitIntent />
      <MobileStickyCta />
    </>
  );
}
