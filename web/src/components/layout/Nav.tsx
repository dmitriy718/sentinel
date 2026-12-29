import { useState, useEffect, useRef, useCallback } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { cn } from '@/lib/utils';
import { Logo } from '@/components/ui/Logo';
import { Button } from '@/components/ui/Button';
import { Menu, X } from 'lucide-react';
import {
  resolveEdgeLabVariant,
  type EdgeLabVariantKey,
} from '@/data/edgelabVariants';

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

const links = [
  { to: '/platform', label: 'Platform' },
  { to: '/solutions', label: 'Solutions' },
  { to: '/pricing', label: 'Pricing' },
  { to: '/edgelab', label: 'EdgeLab' },
  { to: '/about', label: 'About' },
  { to: '/resources', label: 'Resources' },
];

export function Nav() {
  const [scrolled, setScrolled] = useState(false);
  const [openForPathname, setOpenForPathname] = useState<string | null>(null);
  const location = useLocation();
  const isHero = location.pathname === '/';
  const isEdgeLab =
    location.pathname === '/edgelab' ||
    location.pathname === '/sentinel/edgelab';
  const hostname =
    typeof window !== 'undefined' ? window.location.hostname : '';
  const edgeLabVariant: EdgeLabVariantKey | null = isEdgeLab
    ? resolveEdgeLabVariant(
        location.search,
        hostname,
        location.pathname === '/sentinel/edgelab' ? 'sentinel' : 'horizonsvc',
      )
    : null;
  const isDarkEdgeLab =
    edgeLabVariant === 'sentinel' || edgeLabVariant === 'nodeandbench';
  const darkChrome = (isHero && !scrolled) || isDarkEdgeLab;
  const navSurfaceClass =
    edgeLabVariant === 'sentinel'
      ? 'bg-[#050a08]/92 backdrop-blur-md border-b border-emerald-500/20 py-3 shadow-sm'
      : edgeLabVariant === 'nodeandbench'
        ? 'bg-[#09090b]/92 backdrop-blur-md border-b border-amber-500/25 py-3 shadow-sm'
        : edgeLabVariant === 'novahorizon'
          ? 'bg-[#f8f7f4]/92 backdrop-blur-md border-b border-indigo-200/70 py-3 shadow-sm'
          : scrolled || !isHero
            ? 'glass border-b border-border py-3 shadow-sm'
            : 'py-5';
  const activeLinkClass =
    edgeLabVariant === 'sentinel'
      ? 'text-emerald-400'
      : edgeLabVariant === 'nodeandbench'
        ? 'text-amber-400'
        : edgeLabVariant === 'novahorizon'
          ? 'text-indigo-700'
          : 'text-accent-blue';
  const drawerBgClass =
    edgeLabVariant === 'sentinel'
      ? 'bg-[#070d0b] text-emerald-50'
      : edgeLabVariant === 'nodeandbench'
        ? 'bg-[#111113] text-zinc-100'
        : edgeLabVariant === 'novahorizon'
          ? 'bg-[#f8f7f4] text-indigo-950'
          : 'bg-white';
  const drawerBorderClass =
    edgeLabVariant === 'sentinel'
      ? 'border-emerald-500/20'
      : edgeLabVariant === 'nodeandbench'
        ? 'border-zinc-800'
        : edgeLabVariant === 'novahorizon'
          ? 'border-indigo-200/70'
          : 'border-border';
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
        data-nav-theme={edgeLabVariant ?? 'default'}
        className={cn(
          'fixed top-0 left-0 right-0 z-50 transition-all duration-300',
          navSurfaceClass,
        )}
      >
        <div className="max-w-7xl mx-auto px-5 flex items-center justify-between">
          <Logo dark={darkChrome} />

          {/* Desktop */}
          <div className="hidden lg:flex items-center gap-8">
            {links.map((l) => {
              const isActive =
                location.pathname === l.to ||
                (l.to === '/edgelab' && isEdgeLab);
              return (
                <Link
                  key={l.to}
                  to={l.to}
                  onClick={closeMobile}
                  className={cn(
                    'font-heading text-sm font-medium transition-colors duration-200 no-underline',
                    isActive
                      ? activeLinkClass
                      : darkChrome
                        ? 'text-slate-300 hover:text-white'
                        : 'text-content-muted hover:text-content',
                  )}
                >
                  {l.label}
                </Link>
              );
            })}
            {edgeLabVariant === 'sentinel' ? (
              <Link
                to="/demo"
                className="inline-flex items-center justify-center px-4 py-2 rounded-xl font-heading text-sm font-bold bg-emerald-500 text-slate-950 hover:bg-emerald-400 transition-colors no-underline"
              >
                Request Demo
              </Link>
            ) : edgeLabVariant === 'nodeandbench' ? (
              <Link
                to="/demo"
                className="inline-flex items-center justify-center px-4 py-2 rounded-xl font-heading text-sm font-extrabold bg-amber-400 text-slate-950 hover:bg-amber-300 transition-colors no-underline"
              >
                Request Demo
              </Link>
            ) : edgeLabVariant === 'novahorizon' ? (
              <Link
                to="/demo"
                className="inline-flex items-center justify-center px-4 py-2 rounded-xl font-heading text-sm font-semibold bg-indigo-700 text-white hover:bg-indigo-600 transition-colors no-underline"
              >
                Request Demo
              </Link>
            ) : (
              <Button href="/demo" size="sm" glow>
                Request Demo
              </Button>
            )}
          </div>

          {/* Mobile toggle */}
          <button
            ref={toggleBtnRef}
            type="button"
            onClick={toggleMobile}
            className={cn(
              'lg:hidden p-2 rounded-lg transition-colors',
              darkChrome ? 'text-white' : 'text-content',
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
          className={cn(
            'fixed inset-0 z-40 pt-20 px-6 lg:hidden overflow-y-auto',
            drawerBgClass,
          )}
        >
          <div className="flex flex-col gap-1">
            {links.map((l) => {
              const isActive =
                location.pathname === l.to ||
                (l.to === '/edgelab' && isEdgeLab);
              return (
                <Link
                  key={l.to}
                  to={l.to}
                  onClick={closeMobile}
                  className={cn(
                    'font-heading text-lg font-medium py-3 border-b no-underline transition-colors',
                    drawerBorderClass,
                    isActive
                      ? activeLinkClass
                      : isDarkEdgeLab
                        ? 'text-slate-200'
                        : 'text-content',
                  )}
                >
                  {l.label}
                </Link>
              );
            })}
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
