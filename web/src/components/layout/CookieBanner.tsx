import { useState, useEffect } from 'react';
import { Link } from 'react-router-dom';
import { Button } from '@/components/ui/Button';
import { Cookie, X } from 'lucide-react';
import { analyticsWereLoaded, refreshAnalytics } from '@/lib/analytics';

type Consent = {
  essential: true;
  analytics: boolean;
  marketing: boolean;
};

const STORAGE_KEY = 'sentinel-cookie-consent';

function getStored(): Consent | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const value: unknown = JSON.parse(raw);
    if (
      typeof value === 'object' &&
      value !== null &&
      (value as Partial<Consent>).essential === true &&
      typeof (value as Partial<Consent>).analytics === 'boolean' &&
      typeof (value as Partial<Consent>).marketing === 'boolean'
    ) {
      return value as Consent;
    }
    return null;
  } catch {
    return null;
  }
}

interface CookieBannerProps {
  onVisibilityChange?: (visible: boolean) => void;
}

export function CookieBanner({ onVisibilityChange }: CookieBannerProps = {}) {
  const [visible, setVisible] = useState(false);
  const [showPrefs, setShowPrefs] = useState(false);
  const [analytics, setAnalytics] = useState(false);
  const [marketing, setMarketing] = useState(false);

  useEffect(() => {
    onVisibilityChange?.(visible);
  }, [visible, onVisibilityChange]);

  useEffect(() => {
    if (!getStored()) {
      const timer = setTimeout(() => setVisible(true), 1500);
      return () => clearTimeout(timer);
    }
  }, []);

  useEffect(() => {
    const open = () => {
      const current = getStored();
      setAnalytics(current?.analytics ?? false);
      setMarketing(current?.marketing ?? false);
      setShowPrefs(true);
      setVisible(true);
    };
    window.addEventListener('sentinel:open-cookie-settings', open);
    return () => window.removeEventListener('sentinel:open-cookie-settings', open);
  }, []);

  function save(consent: Consent) {
    const previous = getStored();
    const revoked =
      analyticsWereLoaded() &&
      ((previous?.analytics === true && !consent.analytics) ||
        (previous?.marketing === true && !consent.marketing));
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(consent));
    } catch {
      // Storage unavailable (private browsing / quota); proceed in memory.
    }
    setVisible(false);
    if (revoked) {
      window.location.reload();
      return;
    }
    refreshAnalytics();
  }

  function acceptAll() {
    save({ essential: true, analytics: true, marketing: true });
  }

  function acceptEssential() {
    save({ essential: true, analytics: false, marketing: false });
  }

  function savePreferences() {
    save({ essential: true, analytics, marketing });
  }

  if (!visible) return null;

  return (
    <div
      role="region"
      aria-label="Cookie preferences"
      className="fixed bottom-0 left-0 right-0 z-50 p-4 md:p-6 animate-slide-up"
    >
      <div className="max-w-3xl mx-auto bg-white rounded-2xl shadow-elevated border border-border p-5 md:p-6">
        <div className="flex items-start justify-between gap-4 mb-4">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-accent-blue-pale flex items-center justify-center flex-shrink-0">
              <Cookie size={20} className="text-accent-blue" />
            </div>
            <div>
              <h3 className="font-heading font-semibold text-content text-sm">Cookie Preferences</h3>
              <p className="text-xs text-content-muted mt-0.5">
                We use cookies to improve your experience. As a privacy-first company, we keep it minimal.
              </p>
            </div>
          </div>
          <button type="button" onClick={acceptEssential} className="text-content-subtle hover:text-content p-1" aria-label="Dismiss">
            <X size={18} />
          </button>
        </div>

        {showPrefs && (
          <div className="mb-4 space-y-3 border-t border-border pt-4">
            <label className="flex items-center justify-between cursor-not-allowed opacity-60">
              <span className="text-sm text-content-body">Essential Cookies</span>
              <input type="checkbox" checked disabled className="accent-accent-blue" />
            </label>
            <label className="flex items-center justify-between cursor-pointer">
              <span className="text-sm text-content-body">Analytics Cookies</span>
              <input
                type="checkbox"
                checked={analytics}
                onChange={(e) => setAnalytics(e.target.checked)}
                className="accent-accent-blue w-4 h-4"
              />
            </label>
            <label className="flex items-center justify-between cursor-pointer">
              <span className="text-sm text-content-body">Marketing Cookies</span>
              <input
                type="checkbox"
                checked={marketing}
                onChange={(e) => setMarketing(e.target.checked)}
                className="accent-accent-blue w-4 h-4"
              />
            </label>
          </div>
        )}

        <div className="flex flex-wrap items-center gap-3">
          <Button size="sm" onClick={acceptAll}>Accept All</Button>
          <Button size="sm" variant="secondary" onClick={acceptEssential}>Essential Only</Button>
          {!showPrefs ? (
            <button
              type="button"
              onClick={() => setShowPrefs(true)}
              className="text-sm text-content-muted hover:text-accent-blue transition-colors ml-auto"
            >
              Customize
            </button>
          ) : (
            <Button size="sm" variant="ghost" onClick={savePreferences}>Save Preferences</Button>
          )}
          <Link to="/cookies" className="text-xs text-content-subtle hover:text-accent-blue ml-auto no-underline">
            Cookie Policy
          </Link>
        </div>
      </div>
    </div>
  );
}
