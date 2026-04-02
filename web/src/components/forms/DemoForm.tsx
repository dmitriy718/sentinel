import { useState, useCallback } from 'react';
import { Input, SelectField } from '@/components/ui/Input';
import { Button } from '@/components/ui/Button';
import { CheckCircle, Loader2, AlertTriangle } from 'lucide-react';
import { COMPANY } from '@/lib/utils';
import { validateField, formatApiError, RULES } from '@/lib/validation';
import { trackEvent } from '@/lib/analytics';
import { trackConversion } from '@/lib/ab-testing';

const cameraOptions = [
  { value: '', label: 'How many cameras do you need?', disabled: true },
  { value: '1-2', label: '1-2 cameras' },
  { value: '3-4', label: '3-4 cameras' },
  { value: '5-8', label: '5-8 cameras' },
  { value: '8+', label: '8+ cameras' },
  { value: 'none', label: 'No cameras yet' },
];

type FormStatus = 'idle' | 'loading' | 'success' | 'error';

export function DemoForm() {
  const [status, setStatus] = useState<FormStatus>('idle');
  const [apiError, setApiError] = useState<string>('');
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [touched, setTouched] = useState<Record<string, boolean>>({});

  const handleBlur = useCallback((e: React.FocusEvent<HTMLInputElement | HTMLSelectElement>) => {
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

  const handleChange = useCallback((e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => {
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

    const formRules = {
      name: RULES.name,
      business: RULES.business,
      email: RULES.email,
      cameras: RULES.cameras,
    };

    const errors: Record<string, string> = {};
    for (const [field, rule] of Object.entries(formRules)) {
      const error = validateField(field, values[field] ?? '', rule);
      if (error) errors[field] = error;
    }

    if (values['phone']) {
      const phoneErr = validateField('phone', values['phone'], RULES.phone);
      if (phoneErr) errors['phone'] = phoneErr;
    }

    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      setTouched(Object.fromEntries(Object.keys(errors).map(k => [k, true])));
      const firstErrorField = Object.keys(errors)[0];
      const el = form.querySelector<HTMLElement>(`[name="${firstErrorField}"]`);
      el?.focus();
      return;
    }

    setStatus('loading');

    try {
      const apiUrl = import.meta.env.VITE_API_URL as string | undefined;
      if (apiUrl) {
        const res = await fetch(`${apiUrl}/api/demo-requests`, {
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
      trackEvent('demo_request_submitted', {
        cameras: values['cameras'] ?? 'unknown',
      });
      trackConversion('demo_request_submitted');
      form.reset();
    } catch (err) {
      setStatus('error');
      if (err instanceof ApiError) {
        setApiError(formatApiError(err.status, err.body));
      } else {
        setApiError(formatApiError(0));
      }
      console.error('[Sentinel] Demo form submission failed:', err);
    }
  }

  if (status === 'success') {
    return (
      <div className="text-center py-8">
        <CheckCircle size={48} className="text-emerald-500 mx-auto mb-4" />
        <h3 className="font-heading text-xl font-semibold text-content mb-2">Demo Requested!</h3>
        <p className="text-content-body text-sm">
          We'll reach out within 24 hours to schedule your on-site demo.
        </p>
        <p className="text-xs text-content-subtle mt-3">
          Prefer to schedule directly? Call{' '}
          <a href={`tel:${COMPANY.phone.replace(/[^\d+]/g, '')}`} className="font-medium underline">
            {COMPANY.phone}
          </a>
          .
        </p>
      </div>
    );
  }

  const err = (name: string) => touched[name] ? (fieldErrors[name] ?? null) : null;

  return (
    <form onSubmit={handleSubmit} className="space-y-4" noValidate>
      {apiError && (
        <div className="flex items-start gap-3 p-4 rounded-xl border border-red-200 bg-red-50/80" role="alert">
          <AlertTriangle size={20} className="text-red-600 flex-shrink-0 mt-0.5" />
          <div>
            <p className="text-sm font-medium text-red-800">Something went wrong</p>
            <p className="text-sm text-red-700 mt-1">{apiError}</p>
            <p className="text-xs text-red-600 mt-2">
              You can also reach us at{' '}
              <a href={`mailto:${COMPANY.email}`} className="font-medium underline">{COMPANY.email}</a>{' '}
              or call{' '}
              <a href={`tel:${COMPANY.phone.replace(/[^\d+]/g, '')}`} className="font-medium underline">{COMPANY.phone}</a>.
            </p>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <Input
          name="name"
          placeholder="Full name"
          required
          error={err('name')}
          onBlur={handleBlur}
          onChange={handleChange}
        />
        <Input
          name="business"
          placeholder="Business name"
          required
          error={err('business')}
          onBlur={handleBlur}
          onChange={handleChange}
        />
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <Input
          name="email"
          type="email"
          placeholder="Email address"
          required
          error={err('email')}
          onBlur={handleBlur}
          onChange={handleChange}
        />
        <Input
          name="phone"
          type="tel"
          placeholder="Phone number"
          error={err('phone')}
          onBlur={handleBlur}
          onChange={handleChange}
        />
      </div>
      <SelectField
        name="cameras"
        options={cameraOptions}
        required
        error={err('cameras')}
        onBlur={handleBlur}
        onChange={handleChange}
      />
      <Button type="submit" className="w-full" size="lg" glow disabled={status === 'loading'}>
        {status === 'loading' ? (
          <><Loader2 size={18} className="animate-spin" /> Sending...</>
        ) : (
          'Book My Free Demo \u2192'
        )}
      </Button>
      <p className="text-xs text-content-subtle text-center">
        No credit card required. Full Standard tier included in your 7-day trial. Questions? Call {COMPANY.phone}.
      </p>
    </form>
  );
}

class ApiError extends Error {
  constructor(public status: number, public body: string) {
    super(`API error ${status}`);
    this.name = 'ApiError';
  }
}
