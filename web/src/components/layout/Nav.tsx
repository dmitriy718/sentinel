import { useState, useEffect } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { cn } from '@/lib/utils';
import { Logo } from '@/components/ui/Logo';
import { Button } from '@/components/ui/Button';
import { Menu, X } from 'lucide-react';

const links = [
  { to: '/platform', label: 'Platform' },
  { to: '/solutions', label: 'Solutions' },
  { to: '/pricing', label: 'Pricing' },
  { to: '/about', label: 'About' },
  { to: '/resources', label: 'Resources' },
];

export function Nav() {
  const [scrolled, setScrolled] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const location = useLocation();
  const isHero = location.pathname === '/';

  useEffect(() => {
    const onScroll = () => setScrolled(window.scrollY > 40);
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => window.removeEventListener('scroll', onScroll);
  }, []);

  return (
    <>
      <nav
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
                onClick={() => setMobileOpen(false)}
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
            onClick={() => setMobileOpen(!mobileOpen)}
            className={cn(
              'lg:hidden p-2 rounded-lg transition-colors',
              isHero && !scrolled ? 'text-white' : 'text-content',
            )}
            aria-label="Toggle menu"
          >
            {mobileOpen ? <X size={24} /> : <Menu size={24} />}
          </button>
        </div>
      </nav>

      {/* Mobile overlay */}
      {mobileOpen && (
        <div className="fixed inset-0 z-40 bg-white pt-20 px-6 lg:hidden">
          <div className="flex flex-col gap-1">
            {links.map((l) => (
              <Link
                key={l.to}
                to={l.to}
                className={cn(
                  'font-heading text-lg font-medium py-3 border-b border-border no-underline transition-colors',
                  location.pathname === l.to ? 'text-accent-blue' : 'text-content',
                )}
              >
                {l.label}
              </Link>
            ))}
            <div className="mt-6">
              <Button href="/demo" className="w-full" glow onClick={() => setMobileOpen(false)}>
                Request Demo
              </Button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
