import { useState } from 'react';
import { Outlet } from 'react-router-dom';
import { Nav } from './Nav';
import { Footer } from './Footer';
import { CookieBanner } from './CookieBanner';
import { ScrollToTop } from './ScrollToTop';
import { ErrorBoundary } from '@/components/ErrorBoundary';
import { ExitIntent } from '@/components/ExitIntent';
import { MobileStickyCta } from '@/components/MobileStickyCta';

export function Layout() {
  const [cookieBannerOpen, setCookieBannerOpen] = useState(false);

  return (
    <>
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-4 focus:left-4 focus:z-[60] focus:px-4 focus:py-2 focus:rounded-lg focus:bg-slate-900 focus:text-white focus:text-sm focus:font-medium focus:shadow-lg"
      >
        Skip to main content
      </a>
      <ScrollToTop />
      <Nav />
      <ErrorBoundary>
        <main id="main-content" tabIndex={-1} className="min-h-screen focus:outline-none">
          <Outlet />
        </main>
      </ErrorBoundary>
      <Footer />
      <CookieBanner onVisibilityChange={setCookieBannerOpen} />
      <ExitIntent />
      <MobileStickyCta suppressed={cookieBannerOpen} />
    </>
  );
}
