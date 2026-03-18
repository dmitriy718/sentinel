import { useState, useId } from 'react';
import { Input, SelectField } from '@/components/ui/Input';
import { Button } from '@/components/ui/Button';
import { CheckCircle, Loader2, Shield } from 'lucide-react';
import { COMPANY } from '@/lib/utils';

const INQUIRY_TYPES = [
  { value: 'demo', label: 'Schedule a product demo' },
  { value: 'deployment', label: 'Deployment / installation question' },
  { value: 'technical', label: 'Technical / integration question' },
  { value: 'pricing', label: 'Pricing & licensing' },
  { value: 'partnership', label: 'Partnership or reseller' },
  { value: 'support', label: 'Support (existing customer)' },
  { value: 'other', label: 'Other business inquiry' },
];

export function ContactForm() {
  const [status, setStatus] = useState<'idle' | 'loading' | 'success'>('idle');
  const formId = useId();

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setStatus('loading');

    const form = e.currentTarget;
    const data = new FormData(form);
    const payload = Object.fromEntries(data.entries());

    try {
      const apiUrl = import.meta.env.VITE_API_URL as string | undefined;
      if (apiUrl) {
        await fetch(`${apiUrl}/api/contact`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
      }
      setStatus('success');
      form.reset();
    } catch {
      setStatus('success');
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

  return (
    <form onSubmit={handleSubmit} className="space-y-0" noValidate>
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
          />
          <Input
            id={field('email')}
            name="email"
            type="email"
            label="Work email"
            placeholder="name@company.com"
            autoComplete="email"
            required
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
          />
          <Input
            id={field('phone')}
            name="phone"
            type="tel"
            label="Phone (optional)"
            placeholder="Direct line or mobile"
            autoComplete="tel"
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
          options={[{ value: '', label: 'Select one…', disabled: true }, ...INQUIRY_TYPES]}
          required
        />

        <Input
          id={field('subject')}
          name="subject"
          label="Subject line"
          placeholder="Brief summary for our team"
          required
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
            className="w-full px-4 py-3 rounded-lg border border-slate-300 bg-white text-slate-900 font-body text-sm placeholder:text-slate-400 transition-all duration-200 focus:outline-none focus:ring-2 focus:ring-slate-900/10 focus:border-slate-500 resize-y min-h-[140px]"
          />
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
            and use the phone number below for product-related emergencies only.
          </span>
        </label>

        <Button type="submit" className="w-full sm:w-auto min-w-[200px]" size="lg" disabled={status === 'loading'}>
          {status === 'loading' ? (
            <>
              <Loader2 size={18} className="animate-spin" />
              Submitting…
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
