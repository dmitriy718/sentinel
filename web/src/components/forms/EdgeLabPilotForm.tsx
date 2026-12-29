import { useState, useId, useCallback } from 'react';
import { Link } from 'react-router-dom';
import { CheckCircle, Loader2, Shield, AlertTriangle } from 'lucide-react';
import { validateField, formatApiError, RULES } from '@/lib/validation';
import { trackEvent } from '@/lib/analytics';
import { MarketingApiError, postMarketingForm } from '@/lib/marketing-api';
import { EDGELAB_SKUS, type EdgeLabVariantKey } from '@/data/edgelabVariants';
import { cn } from '@/lib/utils';

type FormStatus = 'idle' | 'loading' | 'success' | 'error';

interface EdgeLabPilotFormProps {
  selectedSku: string;
  onSkuChange: (skuId: string) => void;
  sourceTag: string;
  title: string;
  subtitle: string;
  variantKey?: EdgeLabVariantKey;
}

const SKU_OPTIONS = EDGELAB_SKUS.map((sku) => ({
  value: sku.id,
  label: `${sku.name} (${sku.priceRange}/${sku.period})`,
}));

const FORM_THEMES: Record<
  EdgeLabVariantKey,
  {
    shell: string;
    heading: string;
    subtext: string;
    label: string;
    field: string;
    consent: string;
    meta: string;
    button: string;
    icon: string;
    successShell: string;
    successIcon: string;
    successHeading: string;
    successText: string;
    errorShell: string;
    inlineError: string;
  }
> = {
  horizonsvc: {
    shell: 'bg-white border-slate-200 shadow-elevated rounded-2xl',
    heading: 'font-display text-slate-900',
    subtext: 'text-slate-600',
    label: 'text-slate-900',
    field:
      'bg-white border-slate-300 text-slate-900 placeholder:text-slate-400 focus:border-blue-600 focus:ring-blue-600/20',
    consent: 'text-slate-700',
    meta: 'text-slate-500',
    button: 'bg-blue-600 text-white hover:bg-blue-500 shadow-glow-blue',
    icon: 'text-blue-600',
    successShell: 'border-emerald-200 bg-emerald-50',
    successIcon: 'text-emerald-600',
    successHeading: 'text-slate-900',
    successText: 'text-slate-700',
    errorShell: 'border-red-200 bg-red-50 text-red-700',
    inlineError: 'text-red-600',
  },
  sentinel: {
    shell:
      'bg-[#0c1612] border-emerald-500/30 shadow-[0_0_40px_rgba(16,185,129,0.08)] rounded-xl',
    heading: 'font-mono font-bold tracking-tight text-emerald-50',
    subtext: 'text-slate-300',
    label: 'text-emerald-100',
    field:
      'bg-[#070d0b] border-emerald-500/35 text-emerald-50 placeholder:text-slate-500 focus:border-emerald-400 focus:ring-emerald-400/25',
    consent: 'text-slate-300',
    meta: 'text-emerald-300/80 font-mono',
    button: 'bg-emerald-500 text-slate-950 hover:bg-emerald-400 font-bold',
    icon: 'text-emerald-400',
    successShell: 'border-emerald-500/40 bg-emerald-950/60',
    successIcon: 'text-emerald-400',
    successHeading: 'text-emerald-50',
    successText: 'text-slate-200',
    errorShell: 'border-red-400/40 bg-red-950/60 text-red-200',
    inlineError: 'text-red-300',
  },
  novahorizon: {
    shell: 'bg-[#fffefb] border-indigo-200 shadow-card rounded-3xl',
    heading: 'font-display text-indigo-950',
    subtext: 'text-slate-600',
    label: 'text-indigo-950',
    field:
      'bg-white border-indigo-200 text-slate-900 placeholder:text-slate-400 focus:border-indigo-700 focus:ring-indigo-700/20',
    consent: 'text-slate-700',
    meta: 'text-indigo-800/80',
    button: 'bg-indigo-700 text-white hover:bg-indigo-600',
    icon: 'text-indigo-700',
    successShell: 'border-indigo-200 bg-indigo-50',
    successIcon: 'text-indigo-700',
    successHeading: 'text-indigo-950',
    successText: 'text-slate-700',
    errorShell: 'border-red-200 bg-red-50 text-red-700',
    inlineError: 'text-red-600',
  },
  nodeandbench: {
    shell:
      'bg-[#18181b] border-amber-500/40 shadow-[0_0_40px_rgba(245,158,11,0.08)] rounded-lg',
    heading: 'font-heading font-extrabold uppercase tracking-tight text-amber-50',
    subtext: 'text-zinc-300',
    label: 'text-amber-100',
    field:
      'bg-[#0e0e10] border-zinc-600 text-zinc-100 placeholder:text-zinc-500 focus:border-amber-400 focus:ring-amber-400/25',
    consent: 'text-zinc-300',
    meta: 'text-amber-300/90 font-mono',
    button: 'bg-amber-400 text-slate-950 hover:bg-amber-300 font-bold',
    icon: 'text-amber-400',
    successShell: 'border-amber-500/40 bg-amber-950/40',
    successIcon: 'text-amber-400',
    successHeading: 'text-amber-50',
    successText: 'text-zinc-200',
    errorShell: 'border-red-400/40 bg-red-950/60 text-red-200',
    inlineError: 'text-red-300',
  },
};

export function EdgeLabPilotForm({
  selectedSku,
  onSkuChange,
  sourceTag,
  title,
  subtitle,
  variantKey = 'horizonsvc',
}: EdgeLabPilotFormProps) {
  const [status, setStatus] = useState<FormStatus>('idle');
  const [apiError, setApiError] = useState('');
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [touched, setTouched] = useState<Record<string, boolean>>({});
  const formId = useId();
  const t = FORM_THEMES[variantKey];
  const labelTintClass =
    variantKey === 'sentinel'
      ? '[&_label]:text-emerald-100'
      : variantKey === 'nodeandbench'
        ? '[&_label]:text-amber-100'
        : variantKey === 'novahorizon'
          ? '[&_label]:text-indigo-950'
          : '';

  const handleBlur = useCallback(
    (
      e: React.FocusEvent<
        HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement
      >,
    ) => {
      const { name, value } = e.target;
      setTouched((prev) => ({ ...prev, [name]: true }));
      const rule = RULES[name as keyof typeof RULES];
      const error = validateField(name, value, rule);
      setFieldErrors((prev) => {
        if (error) return { ...prev, [name]: error };
        const next = { ...prev };
        delete next[name];
        return next;
      });
    },
    [],
  );

  const handleChange = useCallback(
    (
      e: React.ChangeEvent<
        HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement
      >,
    ) => {
      const { name, value } = e.target;
      if (name === 'sku') {
        onSkuChange(value);
        return;
      }
      if (!touched[name]) return;
      const rule = RULES[name as keyof typeof RULES];
      const error = validateField(name, value, rule);
      setFieldErrors((prev) => {
        if (error) return { ...prev, [name]: error };
        const next = { ...prev };
        delete next[name];
        return next;
      });
    },
    [touched, onSkuChange],
  );

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setApiError('');

    const form = e.currentTarget;
    const data = new FormData(form);
    const values: Record<string, string> = {};
    for (const [k, v] of data.entries()) values[k] = String(v);

    const errors: Record<string, string> = {};
    const formRules = {
      name: RULES.name,
      email: RULES.email,
      organization: RULES.organization,
      message: RULES.message,
    };
    for (const [field, rule] of Object.entries(formRules)) {
      const error = validateField(field, values[field] ?? '', rule);
      if (error) errors[field] = error;
    }

    if (!values['consent_contact']) {
      errors['consent_contact'] =
        'Please authorize us to follow up about your pilot request';
    }

    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      setTouched(Object.fromEntries(Object.keys(errors).map((k) => [k, true])));
      const firstErrorField = Object.keys(errors)[0];
      form.querySelector<HTMLElement>(`[name="${firstErrorField}"]`)?.focus();
      return;
    }

    const skuMeta = EDGELAB_SKUS.find((s) => s.id === selectedSku);
    const skuLabel = skuMeta ? skuMeta.name : selectedSku;
    const payload: Record<string, string> = {
      name: (values['name'] ?? '').trim(),
      email: (values['email'] ?? '').trim(),
      organization: (values['organization'] ?? '').trim(),
      inquiry_type: 'edgelab_pilot',
      subject: `EdgeLab CI Pilot — ${skuLabel}`.slice(0, 200),
      message: `[SKU: ${selectedSku}] ${(values['message'] ?? '').trim()}`.slice(0, 4000),
      source: sourceTag.slice(0, 64),
      consent_contact: 'yes',
    };

    setStatus('loading');
    try {
      await postMarketingForm('/api/contact', payload);
      setStatus('success');
      trackEvent('edgelab_pilot_submitted', {
        sku: selectedSku,
        source: sourceTag,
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
      <div
        className={cn('rounded-2xl border p-8 text-center', t.successShell)}
        role="status"
      >
        <CheckCircle className={cn('w-10 h-10 mx-auto mb-3', t.successIcon)} />
        <h3 className={cn('font-heading text-xl font-bold mb-2', t.successHeading)}>
          Pilot request received
        </h3>
        <p className={cn('text-sm max-w-md mx-auto', t.successText)}>
          We’ll reply within 1–2 business days with real board availability,
          VLAN isolation details, and onboarding timing. No charges occur until
          your board is live and verified.
        </p>
      </div>
    );
  }

  const messageErrorId = `${formId}-message-error`;
  const consentErrorId = `${formId}-consent-error`;

  return (
    <div className={cn('border p-6 md:p-8', t.shell)}>
      <div className="mb-6">
        <h2 className={cn('text-2xl md:text-3xl mb-2', t.heading)}>{title}</h2>
        <p className={cn('text-sm leading-relaxed', t.subtext)}>{subtitle}</p>
      </div>

      {status === 'error' && apiError && (
        <div
          role="alert"
          className={cn(
            'mb-5 flex items-start gap-2.5 rounded-xl border px-4 py-3 text-sm',
            t.errorShell,
          )}
        >
          <AlertTriangle size={16} className="mt-0.5 flex-shrink-0" />
          <span>{apiError}</span>
        </div>
      )}

      <form
        onSubmit={handleSubmit}
        noValidate
        className={cn('space-y-4', labelTintClass)}
      >
        <div className="grid sm:grid-cols-2 gap-4">
          <div>
            <label
              htmlFor={`${formId}-name`}
              className={cn('block text-sm font-heading font-semibold mb-1.5', t.label)}
            >
              Full name
            </label>
            <input
              id={`${formId}-name`}
              name="name"
              placeholder="Jordan Lee"
              autoComplete="name"
              onBlur={handleBlur}
              onChange={handleChange}
              aria-invalid={Boolean(fieldErrors['name'])}
              aria-describedby={fieldErrors['name'] ? `${formId}-name-error` : undefined}
              className={cn(
                'w-full px-4 py-3 rounded-xl border font-body text-sm transition-colors focus:outline-none focus:ring-2',
                fieldErrors['name'] ? 'border-red-500 focus:ring-red-400/25' : t.field,
                fieldErrors['name'] && (variantKey === 'sentinel' ? 'bg-[#070d0b] text-emerald-50 placeholder:text-slate-500' : variantKey === 'nodeandbench' ? 'bg-[#0e0e10] text-zinc-100 placeholder:text-zinc-500' : 'bg-white text-slate-900 placeholder:text-slate-400'),
              )}
            />
            {fieldErrors['name'] && (
              <p id={`${formId}-name-error`} role="alert" className={cn('mt-1 text-xs', t.inlineError)}>
                {fieldErrors['name']}
              </p>
            )}
          </div>

          <div>
            <label
              htmlFor={`${formId}-email`}
              className={cn('block text-sm font-heading font-semibold mb-1.5', t.label)}
            >
              Work email
            </label>
            <input
              id={`${formId}-email`}
              name="email"
              type="email"
              placeholder="jordan@robotics.io"
              autoComplete="email"
              onBlur={handleBlur}
              onChange={handleChange}
              aria-invalid={Boolean(fieldErrors['email'])}
              aria-describedby={fieldErrors['email'] ? `${formId}-email-error` : undefined}
              className={cn(
                'w-full px-4 py-3 rounded-xl border font-body text-sm transition-colors focus:outline-none focus:ring-2',
                fieldErrors['email'] ? 'border-red-500 focus:ring-red-400/25' : t.field,
                fieldErrors['email'] && (variantKey === 'sentinel' ? 'bg-[#070d0b] text-emerald-50 placeholder:text-slate-500' : variantKey === 'nodeandbench' ? 'bg-[#0e0e10] text-zinc-100 placeholder:text-zinc-500' : 'bg-white text-slate-900 placeholder:text-slate-400'),
              )}
            />
            {fieldErrors['email'] && (
              <p id={`${formId}-email-error`} role="alert" className={cn('mt-1 text-xs', t.inlineError)}>
                {fieldErrors['email']}
              </p>
            )}
          </div>
        </div>

        <div className="grid sm:grid-cols-2 gap-4">
          <div>
            <label
              htmlFor={`${formId}-org`}
              className={cn('block text-sm font-heading font-semibold mb-1.5', t.label)}
            >
              Organization / team
            </label>
            <input
              id={`${formId}-org`}
              name="organization"
              placeholder="Northstar Vision Labs"
              autoComplete="organization"
              onBlur={handleBlur}
              onChange={handleChange}
              aria-invalid={Boolean(fieldErrors['organization'])}
              aria-describedby={fieldErrors['organization'] ? `${formId}-org-error` : undefined}
              className={cn(
                'w-full px-4 py-3 rounded-xl border font-body text-sm transition-colors focus:outline-none focus:ring-2',
                fieldErrors['organization'] ? 'border-red-500 focus:ring-red-400/25' : t.field,
                fieldErrors['organization'] && (variantKey === 'sentinel' ? 'bg-[#070d0b] text-emerald-50 placeholder:text-slate-500' : variantKey === 'nodeandbench' ? 'bg-[#0e0e10] text-zinc-100 placeholder:text-zinc-500' : 'bg-white text-slate-900 placeholder:text-slate-400'),
              )}
            />
            {fieldErrors['organization'] && (
              <p id={`${formId}-org-error`} role="alert" className={cn('mt-1 text-xs', t.inlineError)}>
                {fieldErrors['organization']}
              </p>
            )}
          </div>

          <div>
            <label
              htmlFor={`${formId}-sku`}
              className={cn('block text-sm font-heading font-semibold mb-1.5', t.label)}
            >
              Preferred hardware runner
            </label>
            <select
              id={`${formId}-sku`}
              name="sku"
              value={selectedSku}
              onChange={handleChange}
              className={cn(
                'w-full px-4 py-3 rounded-xl border font-body text-sm appearance-auto transition-colors focus:outline-none focus:ring-2',
                t.field,
              )}
            >
              {SKU_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div>
          <label
            htmlFor={`${formId}-message`}
            className={cn(
              'block text-sm font-heading font-semibold mb-1.5',
              t.label,
            )}
          >
            Workloads, frameworks & CI notes
          </label>
          <textarea
            id={`${formId}-message`}
            name="message"
            rows={4}
            placeholder="e.g., Private repo building TensorRT engines + ROS 2 / ONNXRuntime tests, optional RTSP test clip replay..."
            onBlur={handleBlur}
            onChange={handleChange}
            aria-invalid={Boolean(fieldErrors['message'])}
            aria-describedby={fieldErrors['message'] ? messageErrorId : undefined}
            className={cn(
              'w-full rounded-xl border px-4 py-2.5 text-sm focus:outline-none focus:ring-2 transition-colors',
              t.field,
            )}
          />
          {fieldErrors['message'] && (
            <p
              id={messageErrorId}
              role="alert"
              className={cn('mt-1.5 text-xs', t.inlineError)}
            >
              {fieldErrors['message']}
            </p>
          )}
        </div>

        <div>
          <label
            className={cn(
              'flex items-start gap-2.5 text-xs cursor-pointer',
              t.consent,
            )}
          >
            <input
              type="checkbox"
              name="consent_contact"
              value="yes"
              onChange={(e) => {
                if (e.target.checked) {
                  setFieldErrors((prev) => {
                    if (!prev['consent_contact']) return prev;
                    const next = { ...prev };
                    delete next['consent_contact'];
                    return next;
                  });
                }
              }}
              aria-invalid={Boolean(fieldErrors['consent_contact'])}
              aria-describedby={
                fieldErrors['consent_contact'] ? consentErrorId : undefined
              }
              className="mt-0.5 rounded border-slate-400"
            />
            <span>
              I agree to let Horizon Services contact me regarding EdgeLab CI
              beta availability under the{' '}
              <Link to="/terms" className="underline">Beta Terms &amp; AUP</Link>{' '}
              and{' '}
              <Link to="/privacy" className="underline">Privacy Policy</Link>.
              Single-tenant private repos only (no public forks, mining, or
              scanning; 3-mo prepay + $250 setup once confirmed).
            </span>
          </label>
          {fieldErrors['consent_contact'] && (
            <p
              id={consentErrorId}
              role="alert"
              className={cn('mt-1.5 text-xs', t.inlineError)}
            >
              {fieldErrors['consent_contact']}
            </p>
          )}
        </div>

        <div className="pt-2 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <button
            type="submit"
            disabled={status === 'loading'}
            className={cn(
              'inline-flex items-center justify-center gap-2 px-7 py-3.5 rounded-xl font-heading font-semibold text-base transition-all cursor-pointer disabled:opacity-60 disabled:cursor-not-allowed hover:-translate-y-0.5 active:translate-y-0',
              t.button,
            )}
          >
            {status === 'loading' ? (
              <>
                <Loader2 size={18} className="animate-spin" /> Sending...
              </>
            ) : (
              'Request Pilot Slot'
            )}
          </button>
          <span className={cn('inline-flex items-center gap-1.5 text-xs', t.meta)}>
            <Shield size={14} className={t.icon} /> No card required ·
            Attribution: {sourceTag}
          </span>
        </div>
      </form>
    </div>
  );
}
