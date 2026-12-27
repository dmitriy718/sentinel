import { useState, useEffect, useCallback, useRef } from 'react';
import { useLocation } from 'react-router-dom';
import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { X, ShieldCheck, Loader2, Download } from 'lucide-react';
import { COMPANY } from '@/lib/utils';
import { trackEvent } from '@/lib/analytics';
import { validateField, formatApiError, RULES } from '@/lib/validation';
import {
  MarketingApiError,
  postMarketingForm,
} from '@/lib/marketing-api';

const SESSION_KEY = 'sentinel-exit-intent-shown';
const PAGEVIEW_KEY = 'sentinel-pageview-count';

/** Pages where the exit-intent popup is allowed */
const ALLOWED_PATHS = ['/pricing', '/demo', '/contact', '/compare', '/'];

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * Exit-intent popup that offers a lead magnet to recover abandoning visitors.
 * Only shows once per session, after 2+ page views, on high-value pages.
 * Respects marketing cookie consent.
 */
export function ExitIntent() {
  const { pathname } = useLocation();
  const [visible, setVisible] = useState(false);
  const [status, setStatus] = useState<'idle' | 'loading' | 'success'>('idle');
  const [error, setError] = useState('');
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [consent, setConsent] = useState(false);
  const dialogRef = useRef<HTMLDivElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);

  // Track SPA page views across route changes
  useEffect(() => {
    try {
      const count = parseInt(sessionStorage.getItem(PAGEVIEW_KEY) ?? '0', 10) + 1;
      sessionStorage.setItem(PAGEVIEW_KEY, String(count));
    } catch {
      // sessionStorage may be blocked in restricted browsing contexts.
    }
  }, [pathname]);

  // Register exit-intent listener
  useEffect(() => {
    let alreadyShown = false;
    try {
      alreadyShown = sessionStorage.getItem(SESSION_KEY) === 'true';
    } catch {
      return;
    }
    if (alreadyShown) return;

    function handleMouseLeave(e: MouseEvent) {
      if (e.clientY > 10) return;

      let pageViews = 0;
      try {
        pageViews = parseInt(sessionStorage.getItem(PAGEVIEW_KEY) ?? '0', 10);
      } catch {
        return;
      }
      if (pageViews < 2) return;

      if (!ALLOWED_PATHS.includes(window.location.pathname)) return;

      // Check marketing consent
      try {
        const stored = JSON.parse(localStorage.getItem('sentinel-cookie-consent') ?? '{}');
        if (stored.marketing !== true) return;
      } catch {
        return; // Don't show if consent state is corrupted
      }

      previousFocusRef.current =
        document.activeElement instanceof HTMLElement ? document.activeElement : null;
      try {
        sessionStorage.setItem(SESSION_KEY, 'true');
      } catch {
        // Ignore storage write errors when showing the modal for this visit.
      }
      setVisible(true);
      trackEvent('exit_intent_shown', { path: window.location.pathname });
    }

    document.addEventListener('mouseleave', handleMouseLeave);
    return () => document.removeEventListener('mouseleave', handleMouseLeave);
  }, [pathname]);

  // Focus trap and escape key handler
  useEffect(() => {
    if (!visible) return;

    const dialog = dialogRef.current;
    const initialFocus =
      dialog?.querySelector<HTMLElement>('input:not([disabled]), a[href], button:not([disabled])') ??
      dialog;
    initialFocus?.focus();

    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === 'Escape') {
        e.preventDefault();
        setVisible(false);
        trackEvent('exit_intent_dismissed');
        previousFocusRef.current?.focus();
        return;
      }

      if (e.key === 'Tab' && dialogRef.current) {
        const focusable = Array.from(
          dialogRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
        ).filter((el) => el.offsetParent !== null || el === document.activeElement);

        if (focusable.length === 0) {
          e.preventDefault();
          dialogRef.current.focus();
          return;
        }

        const first = focusable[0]!;
        const last = focusable[focusable.length - 1]!;
        const active = document.activeElement;

        if (e.shiftKey) {
          if (active === first || !dialogRef.current.contains(active)) {
            e.preventDefault();
            last.focus();
          }
        } else if (active === last || !dialogRef.current.contains(active)) {
          e.preventDefault();
          first.focus();
        }
      }
    }

    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [visible]);

  const handleClose = useCallback(() => {
    setVisible(false);
    trackEvent('exit_intent_dismissed');
    previousFocusRef.current?.focus();
  }, []);

  const handleSubmit = useCallback(async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setError('');

    const form = e.currentTarget;
    const data = new FormData(form);
    const name = String(data.get('name') ?? '');
    const email = String(data.get('email') ?? '');

    const errors: Record<string, string> = {};
    const nameErr = validateField('name', name, RULES.name);
    if (nameErr) errors['name'] = nameErr;
    const emailErr = validateField('email', email, RULES.email);
    if (emailErr) errors['email'] = emailErr;

    if (!consent) {
      errors['consent'] = 'Please authorize us to send you the checklist';
    }

    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      return;
    }

    setStatus('loading');

    try {
      await postMarketingForm('/api/contact', {
        name,
        email,
        organization: 'N/A',
        inquiry_type: 'demo',
        subject: 'Security Assessment Checklist request',
        message: 'User requested the security assessment checklist.',
        consent_contact: 'yes',
        source: 'exit-intent',
      });
      setStatus('success');
      trackEvent('exit_intent_converted', { path: window.location.pathname });
    } catch (err) {
      if (err instanceof MarketingApiError) {
        setError(formatApiError(err.status, err.responseBody));
      } else {
        setError(formatApiError(0));
      }
      setStatus('idle');
    }
  }, [consent]);

  if (!visible) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/40 backdrop-blur-sm animate-fade-in"
      onClick={(e) => { if (e.target === e.currentTarget) handleClose(); }}
      role="presentation"
    >
      <div
        ref={dialogRef}
        className="bg-white rounded-2xl shadow-2xl border border-slate-200 max-w-md w-full overflow-hidden"
        role="dialog"
        aria-modal="true"
        aria-label="Before you go"
        tabIndex={-1}
      >
        {status === 'success' ? (
          <div className="p-8 text-center">
            <div className="w-14 h-14 rounded-full bg-emerald-100 flex items-center justify-center mx-auto mb-4">
              <ShieldCheck size={28} className="text-emerald-600" />
            </div>
            <h3 className="font-heading text-xl font-semibold text-slate-900 mb-2">
              Your checklist is ready!
            </h3>
            <p className="text-sm text-slate-600 mb-4">
              Download your copy immediately below — we&apos;ve also logged your request for email delivery.
            </p>
            <a
              href="/security-assessment-checklist.pdf"
              download="Horizon-Security-Assessment-Checklist.pdf"
              className="inline-flex items-center justify-center gap-2 w-full py-3 px-5 mb-4 rounded-xl bg-accent-blue text-white font-heading text-sm font-semibold hover:bg-accent-blue-light transition-colors no-underline"
            >
              <Download size={16} />
              Download Security Checklist (PDF)
            </a>
            <p className="text-xs text-slate-500 mb-4">
              Need to talk now? Call {COMPANY.phone} or email {COMPANY.email}.
            </p>
            <button
              type="button"
              onClick={handleClose}
              className="text-sm text-blue-600 hover:underline"
            >
              Close
            </button>
          </div>
        ) : (
          <>
            <div className="relative bg-gradient-to-br from-slate-900 to-slate-800 px-8 py-6 text-white">
              <button
                type="button"
                onClick={handleClose}
                className="absolute top-4 right-4 text-white/60 hover:text-white transition-colors"
                aria-label="Close dialog"
              >
                <X size={20} />
              </button>
              <ShieldCheck size={32} className="text-blue-400 mb-3" />
              <h3 className="font-heading text-xl font-semibold mb-1">
                Wait &mdash; don&apos;t leave empty-handed.
              </h3>
              <p className="text-sm text-slate-300 leading-relaxed">
                Get our free <strong>Security Assessment Checklist</strong> &mdash; the same one our team uses
                to evaluate business security before deploying Sentinel.
              </p>
            </div>

            <form onSubmit={handleSubmit} className="p-6 space-y-4" noValidate>
              {error && (
                <p className="text-xs text-red-600 bg-red-50 p-3 rounded-lg" role="alert">{error}</p>
              )}
              <Input
                id="exit-intent-name"
                label="Your name"
                name="name"
                placeholder="Jane Smith"
                autoComplete="name"
                required
                error={fieldErrors['name'] ?? null}
                onChange={() => setFieldErrors(prev => { const n = { ...prev }; delete n['name']; return n; })}
              />
              <Input
                id="exit-intent-email"
                label="Work email"
                name="email"
                type="email"
                placeholder="name@company.com"
                autoComplete="email"
                required
                error={fieldErrors['email'] ?? null}
                onChange={() => setFieldErrors(prev => { const n = { ...prev }; delete n['email']; return n; })}
              />
              <label className="flex items-start gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={consent}
                  onChange={(e) => {
                    setConsent(e.target.checked);
                    if (e.target.checked) {
                      setFieldErrors(prev => { const n = { ...prev }; delete n['consent']; return n; });
                    }
                  }}
                  className="mt-1 h-4 w-4 rounded border-slate-300 text-slate-900 focus:ring-slate-900"
                />
                <span className="text-[11px] text-slate-500 leading-relaxed">
                  I authorize {COMPANY.name} to send me the checklist and follow up by email or phone.
                </span>
              </label>
              {fieldErrors['consent'] && (
                <p className="text-xs text-red-600 -mt-2" role="alert">{fieldErrors['consent']}</p>
              )}
              <Button type="submit" className="w-full" size="lg" disabled={status === 'loading'}>
                {status === 'loading' ? (
                  <><Loader2 size={18} className="animate-spin" /> Sending...</>
                ) : (
                  'Send me the checklist'
                )}
              </Button>
              <p className="text-[10px] text-slate-400 text-center">
                No spam. Unsubscribe anytime. {COMPANY.name} respects your privacy. Reach us at {COMPANY.phone}.
              </p>
            </form>
          </>
        )}
      </div>
    </div>
  );
}
