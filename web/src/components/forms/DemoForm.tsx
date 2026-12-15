import { useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Input, SelectField } from '@/components/ui/Input';
import { Button } from '@/components/ui/Button';
import { CheckCircle, Loader2, AlertTriangle } from 'lucide-react';
import { COMPANY, formatPrice } from '@/lib/utils';
import { PLANS } from '@/lib/plans';
import { validateField, formatApiError, RULES } from '@/lib/validation';
import { trackEvent } from '@/lib/analytics';
import {
  MarketingApiError,
  postMarketingForm,
} from '@/lib/marketing-api';

const cameraOptions = [
  { value: '', label: 'Select camera count', disabled: true },
  { value: '1-2', label: '1-2 cameras' },
  { value: '3-4', label: '3-4 cameras' },
  { value: '5-8', label: '5-8 cameras' },
  { value: '8+', label: '8+ cameras' },
  { value: 'none', label: 'No cameras yet' },
];

const planOptions = [
  { value: '', label: 'Recommend a tier during my demo' },
  ...PLANS.map((p) => ({
    value: p.id,
    label: `${p.name} — ${formatPrice(p.price)}/${p.period} (${p.cameras} camera${p.cameras > 1 ? 's' : ''})`,
  })),
];

function normalizePlanParam(raw: string | null): string {
  const candidate = (raw ?? '').trim().toLowerCase();
  return PLANS.some((p) => p.id === candidate) ? candidate : '';
}

function defaultCamerasForPlan(planId: string): string {
  if (planId === 'basic' || planId === 'standard') return '1-2';
  if (planId === 'premium') return '3-4';
  return '';
}

type FormStatus = 'idle' | 'loading' | 'success' | 'error';

export function DemoForm() {
  const [searchParams] = useSearchParams();
  const urlPlan = normalizePlanParam(searchParams.get('plan'));

  const [status, setStatus] = useState<FormStatus>('idle');
  const [apiError, setApiError] = useState<string>('');
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [touched, setTouched] = useState<Record<string, boolean>>({});
  const [planOverride, setPlanOverride] = useState<{ baseUrlPlan: string; value: string } | null>(null);
  const [cameraOverride, setCameraOverride] = useState<{ baseUrlPlan: string; value: string } | null>(null);

  const selectedPlan =
    planOverride && planOverride.baseUrlPlan === urlPlan ? planOverride.value : urlPlan;
  const selectedCameras =
    cameraOverride && cameraOverride.baseUrlPlan === urlPlan
      ? cameraOverride.value
      : defaultCamerasForPlan(urlPlan);

  function handleBlur(e: React.FocusEvent<HTMLInputElement | HTMLSelectElement>) {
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
  }

  function handleChange(e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) {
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
  }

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

    if (!values['plan']) {
      delete values['plan'];
    }

    setStatus('loading');

    try {
      await postMarketingForm('/api/demo-requests', values);
      setStatus('success');
      trackEvent('demo_request_submitted', {
        cameras: values['cameras'] ?? 'unknown',
        plan: values['plan'] ?? 'undecided',
      });
      form.reset();
    } catch (err) {
      setStatus('error');
      if (err instanceof MarketingApiError) {
        setApiError(formatApiError(err.status, err.responseBody));
      } else {
        setApiError(formatApiError(0));
      }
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
          id="demo-name"
          label="Full name"
          name="name"
          placeholder="Jane Smith"
          autoComplete="name"
          required
          error={err('name')}
          onBlur={handleBlur}
          onChange={handleChange}
        />
        <Input
          id="demo-business"
          label="Business name"
          name="business"
          placeholder="Business or site name"
          autoComplete="organization"
          required
          error={err('business')}
          onBlur={handleBlur}
          onChange={handleChange}
        />
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <Input
          id="demo-email"
          label="Email address"
          name="email"
          type="email"
          placeholder="name@company.com"
          autoComplete="email"
          required
          error={err('email')}
          onBlur={handleBlur}
          onChange={handleChange}
        />
        <Input
          id="demo-phone"
          label="Phone number (optional)"
          name="phone"
          type="tel"
          placeholder="Direct line or mobile"
          autoComplete="tel"
          error={err('phone')}
          onBlur={handleBlur}
          onChange={handleChange}
        />
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <SelectField
          id="demo-plan"
          label="Preferred plan"
          name="plan"
          options={planOptions}
          value={selectedPlan}
          onChange={(e) => {
            const nextPlan = e.target.value;
            setPlanOverride({ baseUrlPlan: urlPlan, value: nextPlan });
            if (nextPlan && !selectedCameras) {
              setCameraOverride({
                baseUrlPlan: urlPlan,
                value: defaultCamerasForPlan(nextPlan),
              });
            }
          }}
        />
        <SelectField
          id="demo-cameras"
          label="Cameras needed"
          name="cameras"
          options={cameraOptions}
          value={selectedCameras}
          required
          error={err('cameras')}
          onBlur={handleBlur}
          onChange={(e) => {
            setCameraOverride({ baseUrlPlan: urlPlan, value: e.target.value });
            handleChange(e);
          }}
        />
      </div>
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
