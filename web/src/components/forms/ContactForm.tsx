import { useState, useId, useCallback } from 'react';
import { Input, SelectField } from '@/components/ui/Input';
import { Button } from '@/components/ui/Button';
import { CheckCircle, Loader2, Shield, AlertTriangle } from 'lucide-react';
import { COMPANY } from '@/lib/utils';
import { validateField, formatApiError, RULES } from '@/lib/validation';
import { trackEvent } from '@/lib/analytics';
import { trackConversion } from '@/lib/ab-testing';

const INQUIRY_TYPES = [
  { value: 'demo', label: 'Schedule a product demo' },
  { value: 'deployment', label: 'Deployment / installation question' },
  { value: 'technical', label: 'Technical / integration question' },
  { value: 'pricing', label: 'Pricing & licensing' },
  { value: 'partnership', label: 'Partnership or reseller' },
  { value: 'support', label: 'Support (existing customer)' },
  { value: 'other', label: 'Other business inquiry' },
];

type FormStatus = 'idle' | 'loading' | 'success' | 'error';

export function ContactForm() {
  const [status, setStatus] = useState<FormStatus>('idle');
  const [apiError, setApiError] = useState<string>('');
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [touched, setTouched] = useState<Record<string, boolean>>({});
  const formId = useId();

  const handleBlur = useCallback((e: React.FocusEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>) => {
    const { name, value } = e.target;
    setTouched(prev => ({ ...prev, [name]: true }));
    const rule = RULES[name as keyof typeof RULES];
    const error = validateField(name, value, rule);
    setFieldErrors(prev => {
      if (error) return { ...prev, [name]: error };
      const next = { ...prev };
      delete next[name];
      return next;
    });
  }, []);

  const handleChange = useCallback((e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>) => {
    const { name, value } = e.target;
    if (!touched[name]) return;
    const rule = RULES[name as keyof typeof RULES];
    const error = validateField(name, value, rule);
    setFieldErrors(prev => {
      if (error) return { ...prev, [name]: error };
      const next = { ...prev };
      delete next[name];
      return next;
    });
  }, [touched]);

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setApiError('');

    const form = e.currentTarget;
    const data = new FormData(form);
    const values: Record<string, string> = {};
    for (const [k, v] of data.entries()) values[k] = String(v);

    // Validate all fields
    const formRules = {
      name: RULES.name,
      email: RULES.email,
      organization: RULES.organization,
      inquiry_type: RULES.inquiry_type,
      subject: RULES.subject,
      message: RULES.message,
    };

    const errors: Record<string, string> = {};
    for (const [field, rule] of Object.entries(formRules)) {
      const error = validateField(field, values[field] ?? '', rule);
      if (error) errors[field] = error;
    }

    // Validate optional phone only if provided
    if (values['phone']) {
      const phoneErr = validateField('phone', values['phone'], RULES.phone);
      if (phoneErr) errors['phone'] = phoneErr;
    }

    // Check consent
    if (!values['consent_contact']) {
      errors['consent_contact'] = 'Please authorize us to respond to your inquiry';
    }

    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      setTouched(Object.fromEntries(Object.keys(errors).map(k => [k, true])));
      // Focus the first field with an error
      const firstErrorField = Object.keys(errors)[0];
      const el = form.querySelector<HTMLElement>(`[name="${firstErrorField}"]`);
      el?.focus();
      return;
    }

    setStatus('loading');

    try {
      const apiUrl = import.meta.env.VITE_API_URL as string | undefined;
      if (apiUrl) {
        const res = await fetch(`${apiUrl}/api/contact`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(values),
        });
        if (!res.ok) {
          const body = await res.text().catch(() => '');
          throw new ApiError(res.status, body);
        }
      }
      setStatus('success');
      trackEvent('contact_form_submitted', {
        inquiry_type: values['inquiry_type'] ?? 'unknown',
      });
      trackConversion('contact_form_submitted');
      form.reset();
    } catch (err) {
      setStatus('error');
      if (err instanceof ApiError) {
        setApiError(formatApiError(err.status, err.body));
      } else {
        setApiError(formatApiError(0));
      }
      console.error('[Sentinel] Contact form submission failed:', err);
    }
  }

  if (status === 'success') {
    return (
      <div className="border border-emerald-200 bg-emerald-50/80 rounded-xl p-8 text-center">
        <div className="w-14 h-14 rounded-full bg-emerald-100 flex items-center justify-center mx-auto mb-5">
          <CheckCircle size={32} className="text-emerald-600" strokeWidth={2} />
        </div>
        <h3 className="font-heading text-xl font-semibold text-slate-900 mb-2">
          Inquiry received
        </h3>
        <p className="text-slate-700 text-sm leading-relaxed max-w-md mx-auto mb-4">
          Your message has been routed to our team. A member of Horizon Services will respond
          within <strong>one business day</strong> at the email address you provided.
        </p>
        <p className="text-xs text-slate-500">
          For time-sensitive security matters, call{' '}
          <a href={`tel:${COMPANY.phone.replace(/[^\d+]/g, '')}`} className="font-medium text-accent-blue no-underline hover:underline">
            {COMPANY.phone}
          </a>
          .
        </p>
      </div>
    );
  }

  const field = (suffix: string) => `${formId}-${suffix}`;
  const err = (name: string) => touched[name] ? (fieldErrors[name] ?? null) : null;

  return (
    <form onSubmit={handleSubmit} className="space-y-0" noValidate>
      {apiError && (
        <div className="mb-6 flex items-start gap-3 p-4 rounded-xl border border-red-200 bg-red-50/80" role="alert">
          <AlertTriangle size={20} className="text-red-600 flex-shrink-0 mt-0.5" />
          <div>
            <p className="text-sm font-medium text-red-800">Submission failed</p>
            <p className="text-sm text-red-700 mt-1">{apiError}</p>
            {status === 'error' && (
              <p className="text-xs text-red-600 mt-2">
                You can also reach us directly at{' '}
                <a href={`mailto:${COMPANY.email}`} className="font-medium underline">{COMPANY.email}</a>{' '}
                or call{' '}
                <a href={`tel:${COMPANY.phone.replace(/[^\d+]/g, '')}`} className="font-medium underline">{COMPANY.phone}</a>.
              </p>
            )}
          </div>
        </div>
      )}

      <fieldset className="border-0 p-0 m-0 space-y-5">
        <legend className="sr-only">Contact and organization</legend>
        <div className="flex items-center gap-2 pb-1 border-b border-slate-200 mb-1">
          <span className="text-[11px] font-heading font-semibold uppercase tracking-[0.14em] text-slate-500">
            Your details
          </span>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-5 gap-y-4">
          <Input
            id={field('name')}
            name="name"
            label="Full name"
            placeholder="Jane Smith"
            autoComplete="name"
            required
            error={err('name')}
            onBlur={handleBlur}
            onChange={handleChange}
          />
          <Input
            id={field('email')}
            name="email"
            type="email"
            label="Work email"
            placeholder="name@company.com"
            autoComplete="email"
            required
            error={err('email')}
            onBlur={handleBlur}
            onChange={handleChange}
          />
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-5 gap-y-4">
          <Input
            id={field('organization')}
            name="organization"
            label="Organization"
            placeholder="Company or site name"
            autoComplete="organization"
            required
            error={err('organization')}
            onBlur={handleBlur}
            onChange={handleChange}
          />
          <Input
            id={field('phone')}
            name="phone"
            type="tel"
            label="Phone (optional)"
            placeholder="Direct line or mobile"
            autoComplete="tel"
            error={err('phone')}
            onBlur={handleBlur}
            onChange={handleChange}
          />
        </div>
      </fieldset>

      <fieldset className="border-0 p-0 m-0 space-y-5 pt-8 mt-8 border-t border-slate-200">
        <legend className="sr-only">Inquiry</legend>
        <div className="flex items-center gap-2 pb-1 border-b border-slate-200 mb-1 -mt-2">
          <span className="text-[11px] font-heading font-semibold uppercase tracking-[0.14em] text-slate-500">
            Inquiry
          </span>
        </div>

        <SelectField
          id={field('inquiry_type')}
          name="inquiry_type"
          label="Reason for contact"
          options={[{ value: '', label: 'Select one\u2026', disabled: true }, ...INQUIRY_TYPES]}
          required
          error={err('inquiry_type')}
          onBlur={handleBlur}
          onChange={handleChange}
        />

        <Input
          id={field('subject')}
          name="subject"
          label="Subject line"
          placeholder="Brief summary for our team"
          required
          error={err('subject')}
          onBlur={handleBlur}
          onChange={handleChange}
        />

        <div>
          <label htmlFor={field('message')} className="block text-sm font-medium text-slate-700 mb-1.5">
            Message
          </label>
          <p className="text-xs text-slate-500 mb-2">
            Include location, number of cameras, or timeline if relevant. Minimum detail helps us route your inquiry.
          </p>
          <textarea
            id={field('message')}
            name="message"
            required
            minLength={24}
            rows={6}
            placeholder="Describe your requirements, questions, or how we can assist."
            aria-invalid={err('message') ? 'true' : undefined}
            aria-describedby={err('message') ? `${field('message')}-error` : undefined}
            className={`w-full px-4 py-3 rounded-lg border ${
              err('message')
                ? 'border-red-400 focus:ring-red-200 focus:border-red-500'
                : 'border-slate-300 focus:ring-slate-900/10 focus:border-slate-500'
            } bg-white text-slate-900 font-body text-sm placeholder:text-slate-400 transition-all duration-200 focus:outline-none focus:ring-2 resize-y min-h-[140px]`}
            onBlur={handleBlur}
            onChange={handleChange}
          />
          {err('message') && (
            <p id={`${field('message')}-error`} className="mt-1 text-xs text-red-600" role="alert">
              {err('message')}
            </p>
          )}
        </div>
      </fieldset>

      <div className="pt-6 space-y-4">
        <label className="flex items-start gap-3 cursor-pointer group">
          <input
            type="checkbox"
            name="consent_contact"
            value="yes"
            required
            className="mt-1 h-4 w-4 rounded border-slate-300 text-slate-900 focus:ring-slate-900"
          />
          <span className="text-xs text-slate-600 leading-relaxed">
            I authorize Horizon Services to use the information above to respond to this inquiry.
            I understand this form is not for emergency dispatch — for urgent on-site incidents, contact local authorities
            and use our support line at {COMPANY.phone} for product-related emergencies only.
          </span>
        </label>
        {fieldErrors['consent_contact'] && touched['consent_contact'] && (
          <p className="text-xs text-red-600 ml-7" role="alert">
            {fieldErrors['consent_contact']}
          </p>
        )}

        <Button type="submit" className="w-full sm:w-auto min-w-[200px]" size="lg" disabled={status === 'loading'}>
          {status === 'loading' ? (
            <>
              <Loader2 size={18} className="animate-spin" />
              Submitting&hellip;
            </>
          ) : (
            'Submit inquiry'
          )}
        </Button>

        <p className="flex items-start gap-2 text-[11px] text-slate-500 leading-relaxed">
          <Shield size={14} className="text-slate-400 flex-shrink-0 mt-0.5" aria-hidden />
          <span>
            Transmission is encrypted (HTTPS). Do not include passwords, credentials, or legally privileged content in this form.
          </span>
        </p>
      </div>
    </form>
  );
}

class ApiError extends Error {
  constructor(public status: number, public body: string) {
    super(`API error ${status}`);
    this.name = 'ApiError';
  }
}
