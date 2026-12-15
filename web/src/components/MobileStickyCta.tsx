import { useState, useEffect } from 'react';
import { useLocation, Link } from 'react-router-dom';

/** Paths where the sticky CTA should NOT appear (already have forms or are low-intent) */
const HIDDEN_PATHS = ['/demo', '/contact', '/privacy', '/terms', '/cookies'];

/**
 * Sticky bottom CTA bar visible only on mobile (< 768px).
 * Appears after scrolling past the hero section (300px).
 * Provides a persistent conversion action that stays within thumb reach.
 */
interface MobileStickyCtaProps {
  suppressed?: boolean;
}

export function MobileStickyCta({ suppressed = false }: MobileStickyCtaProps = {}) {
  const [visible, setVisible] = useState(false);
  const { pathname } = useLocation();
  const hidden = HIDDEN_PATHS.includes(pathname) || suppressed;

  useEffect(() => {
    if (hidden) return;

    function handleScroll() {
      setVisible(window.scrollY > 300);
    }

    window.addEventListener('scroll', handleScroll, { passive: true });
    const frame = window.requestAnimationFrame(handleScroll);
    return () => {
      window.cancelAnimationFrame(frame);
      window.removeEventListener('scroll', handleScroll);
    };
  }, [hidden]);

  if (hidden || !visible) return null;

  return (
    <div className="fixed bottom-0 left-0 right-0 z-40 md:hidden p-3 bg-white/95 backdrop-blur-md border-t border-slate-200 shadow-lg safe-bottom">
      <Link
        to="/demo"
        className="flex items-center justify-center gap-2 w-full py-3 px-6 bg-slate-900 text-white text-sm font-medium rounded-xl hover:bg-slate-800 active:scale-[0.98] transition-all no-underline"
      >
        Book a Free Demo
        <span aria-hidden>&rarr;</span>
      </Link>
    </div>
  );
}
