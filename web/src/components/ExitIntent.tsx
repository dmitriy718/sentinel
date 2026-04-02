import { useState, useEffect, useCallback, useRef } from 'react';
import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { X, ShieldCheck, Loader2 } from 'lucide-react';
import { COMPANY } from '@/lib/utils';
import { trackEvent } from '@/lib/analytics';
import { validateField, formatApiError, RULES } from '@/lib/validation';

const SESSION_KEY = 'sentinel-exit-intent-shown';
const PAGEVIEW_KEY = 'sentinel-pageview-count';

/** Pages where the exit-intent popup is allowed */
const ALLOWED_PATHS = ['/pricing', '/demo', '/contact', '/compare', '/'];

class ApiError extends Error {
  constructor(public status: number, public body: string) {
    super(`API error ${status}`);
    this.name = 'ApiError';
  }
}

/**
 * Exit-intent popup that offers a lead magnet to recover abandoning visitors.
 * Only shows once per session, after 2+ page views, on high-value pages.
 * Respects marketing cookie consent.
 */
export function ExitIntent() {
  const [visible, setVisible] = useState(false);
  const [status, setStatus] = useState<'idle' | 'loading' | 'success'>('idle');
  const [error, setError] = useState('');
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [consent, setConsent] = useState(false);
  const dialogRef = useRef<HTMLDivElement>(null);

  // Track page views
  useEffect(() => {
    const count = parseInt(sessionStorage.getItem(PAGEVIEW_KEY) ?? '0', 10) + 1;
    sessionStorage.setItem(PAGEVIEW_KEY, String(count));
  }, []);

  // Register exit-intent listener
  useEffect(() => {
    const alreadyShown = sessionStorage.getItem(SESSION_KEY) === 'true';
    if (alreadyShown) return;

    function handleMouseLeave(e: MouseEvent) {
      if (e.clientY > 10) return;

      const pageViews = parseInt(sessionStorage.getItem(PAGEVIEW_KEY) ?? '0', 10);
      if (pageViews < 2) return;

      if (!ALLOWED_PATHS.includes(window.location.pathname)) return;

      // Check marketing consent
      try {
        const stored = JSON.parse(localStorage.getItem('sentinel-cookie-consent') ?? '{}');
        if (stored.marketing === false) return;
      } catch {
        return; // Don't show if consent state is corrupted
      }

      sessionStorage.setItem(SESSION_KEY, 'true');
      setVisible(true);
      trackEvent('exit_intent_shown', { path: window.location.pathname });
    }

    document.addEventListener('mouseleave', handleMouseLeave);
    return () => document.removeEventListener('mouseleave', handleMouseLeave);
  }, []);

  // Focus trap and escape key handler
  useEffect(() => {
    if (!visible) return;

    // Focus the dialog when it opens
    dialogRef.current?.focus();

    function handleKeyDown(e: KeyboardEvent) {
      if (e.key === 'Escape') {
        setVisible(false);
        trackEvent('exit_intent_dismissed');
      }
    }

    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [visible]);

  const handleClose = useCallback(() => {
    setVisible(false);
    trackEvent('exit_intent_dismissed');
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
      const apiUrl = import.meta.env.VITE_API_URL as string | undefined;
      if (apiUrl) {
        const res = await fetch(`${apiUrl}/api/contact`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            name,
            email,
            organization: 'N/A',
            inquiry_type: 'demo',
            subject: 'Exit-intent lead magnet: Security Assessment Checklist',
            message: 'User requested the free security assessment checklist via exit-intent popup.',
            consent_contact: 'yes',
            source: 'exit-intent',
          }),
        });
        if (!res.ok) {
          const body = await res.text().catch(() => '');
          throw new ApiError(res.status, body);
        }
      }
      setStatus('success');
      trackEvent('exit_intent_converted', { path: window.location.pathname });
    } catch (err) {
      if (err instanceof ApiError) {
        setError(formatApiError(err.status, err.body));
      } else {
        setError(formatApiError(0));
      }
      setStatus('idle');
      console.error('[Sentinel] Exit-intent form submission failed:', err);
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
              Check your inbox!
            </h3>
            <p className="text-sm text-slate-600 mb-4">
              We'll send the Security Assessment Checklist to your email shortly.
            </p>
            <p className="text-xs text-slate-500 mb-4">
              Need to talk now? Call {COMPANY.phone} or email {COMPANY.email}.
            </p>
            <button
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
                onClick={handleClose}
                className="absolute top-4 right-4 text-white/60 hover:text-white transition-colors"
                aria-label="Close dialog"
              >
                <X size={20} />
              </button>
              <ShieldCheck size={32} className="text-blue-400 mb-3" />
              <h3 className="font-heading text-xl font-semibold mb-1">
                Wait &mdash; don't leave empty-handed.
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
                name="name"
                placeholder="Your name"
                required
                error={fieldErrors['name'] ?? null}
                onChange={() => setFieldErrors(prev => { const n = { ...prev }; delete n['name']; return n; })}
              />
              <Input
                name="email"
                type="email"
                placeholder="Work email"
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
