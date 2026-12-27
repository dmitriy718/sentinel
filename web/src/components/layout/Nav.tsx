import { useState, useEffect, useRef, useCallback } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { cn } from '@/lib/utils';
import { Logo } from '@/components/ui/Logo';
import { Button } from '@/components/ui/Button';
import { Menu, X } from 'lucide-react';

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

const links = [
  { to: '/platform', label: 'Platform' },
  { to: '/solutions', label: 'Solutions' },
  { to: '/pricing', label: 'Pricing' },
  { to: '/about', label: 'About' },
  { to: '/resources', label: 'Resources' },
];

export function Nav() {
  const [scrolled, setScrolled] = useState(false);
  const [openForPathname, setOpenForPathname] = useState<string | null>(null);
  const location = useLocation();
  const isHero = location.pathname === '/';
  const mobileOpen = openForPathname === location.pathname;
  const drawerRef = useRef<HTMLDivElement>(null);
  const toggleBtnRef = useRef<HTMLButtonElement>(null);
  const wasOpenRef = useRef(false);

  useEffect(() => {
    const onScroll = () => setScrolled(window.scrollY > 40);
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => window.removeEventListener('scroll', onScroll);
  }, []);

  const closeMobile = useCallback(() => setOpenForPathname(null), []);
  const toggleMobile = () =>
    setOpenForPathname((prev) => (prev === location.pathname ? null : location.pathname));

  useEffect(() => {
    if (!mobileOpen) {
      if (wasOpenRef.current) {
        wasOpenRef.current = false;
        toggleBtnRef.current?.focus();
      }
      return;
    }

    wasOpenRef.current = true;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';

    const firstLink = drawerRef.current?.querySelector<HTMLElement>(FOCUSABLE_SELECTOR);
    firstLink?.focus();

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        closeMobile();
        return;
      }
      if (e.key === 'Tab') {
        const elements: HTMLElement[] = [];
        if (toggleBtnRef.current) elements.push(toggleBtnRef.current);
        if (drawerRef.current) {
          elements.push(
            ...Array.from(drawerRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)),
          );
        }
        if (elements.length === 0) return;
        const first = elements[0]!;
        const last = elements[elements.length - 1]!;
        const active = document.activeElement;
        if (e.shiftKey) {
          if (active === first || !elements.includes(active as HTMLElement)) {
            e.preventDefault();
            last.focus();
          }
        } else if (active === last || !elements.includes(active as HTMLElement)) {
          e.preventDefault();
          first.focus();
        }
      }
    };

    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.body.style.overflow = prevOverflow;
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [mobileOpen, closeMobile]);

  return (
    <>
      <nav
        aria-label="Primary"
        className={cn(
          'fixed top-0 left-0 right-0 z-50 transition-all duration-300',
          scrolled || !isHero
            ? 'glass border-b border-border py-3 shadow-sm'
            : isHero
              ? 'py-5'
              : 'py-4',
        )}
      >
        <div className="max-w-7xl mx-auto px-5 flex items-center justify-between">
          <Logo dark={isHero && !scrolled} />

          {/* Desktop */}
          <div className="hidden lg:flex items-center gap-8">
            {links.map((l) => (
              <Link
                key={l.to}
                to={l.to}
                onClick={closeMobile}
                className={cn(
                  'font-heading text-sm font-medium transition-colors duration-200 no-underline',
                  location.pathname === l.to
                    ? 'text-accent-blue'
                    : isHero && !scrolled
                      ? 'text-slate-300 hover:text-white'
                      : 'text-content-muted hover:text-content',
                )}
              >
                {l.label}
              </Link>
            ))}
            <Button href="/demo" size="sm" glow>
              Request Demo
            </Button>
          </div>

          {/* Mobile toggle */}
          <button
            ref={toggleBtnRef}
            type="button"
            onClick={toggleMobile}
            className={cn(
              'lg:hidden p-2 rounded-lg transition-colors',
              isHero && !scrolled ? 'text-white' : 'text-content',
            )}
            aria-label="Toggle menu"
            aria-expanded={mobileOpen}
            aria-controls="mobile-nav-drawer"
          >
            {mobileOpen ? <X size={24} /> : <Menu size={24} />}
          </button>
        </div>
      </nav>

      {/* Mobile overlay */}
      {mobileOpen && (
        <div
          ref={drawerRef}
          id="mobile-nav-drawer"
          role="dialog"
          aria-modal="true"
          aria-label="Mobile navigation"
          tabIndex={-1}
          className="fixed inset-0 z-40 bg-white pt-20 px-6 lg:hidden overflow-y-auto"
        >
          <div className="flex flex-col gap-1">
            {links.map((l) => (
              <Link
                key={l.to}
                to={l.to}
                onClick={closeMobile}
                className={cn(
                  'font-heading text-lg font-medium py-3 border-b border-border no-underline transition-colors',
                  location.pathname === l.to ? 'text-accent-blue' : 'text-content',
                )}
              >
                {l.label}
              </Link>
            ))}
            <div className="mt-6">
              <Button href="/demo" className="w-full" glow onClick={closeMobile}>
                Request Demo
              </Button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
