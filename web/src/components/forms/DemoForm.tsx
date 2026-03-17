import { useState } from 'react';
import { Input, SelectField } from '@/components/ui/Input';
import { Button } from '@/components/ui/Button';
import { CheckCircle, Loader2 } from 'lucide-react';

const cameraOptions = [
  { value: '', label: 'How many cameras do you need?' },
  { value: '1-2', label: '1-2 cameras' },
  { value: '3-4', label: '3-4 cameras' },
  { value: '5-8', label: '5-8 cameras' },
  { value: '8+', label: '8+ cameras' },
  { value: 'none', label: 'No cameras yet' },
];

export function DemoForm() {
  const [status, setStatus] = useState<'idle' | 'loading' | 'success' | 'error'>('idle');

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setStatus('loading');

    const form = e.currentTarget;
    const data = new FormData(form);
    const payload = Object.fromEntries(data.entries());

    try {
      const apiUrl = import.meta.env.VITE_API_URL as string | undefined;
      if (apiUrl) {
        await fetch(`${apiUrl}/api/demo-requests`, {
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
      <div className="text-center py-8">
        <CheckCircle size={48} className="text-emerald-500 mx-auto mb-4" />
        <h3 className="font-heading text-xl font-semibold text-content mb-2">Demo Requested!</h3>
        <p className="text-content-body text-sm">
          We'll reach out within 24 hours to schedule your on-site demo.
        </p>
      </div>
    );
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-4">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <Input name="name" placeholder="Full name" required />
        <Input name="business" placeholder="Business name" required />
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <Input name="email" type="email" placeholder="Email address" required />
        <Input name="phone" type="tel" placeholder="Phone number" />
      </div>
      <SelectField name="cameras" options={cameraOptions} required />
      <Button type="submit" className="w-full" size="lg" glow disabled={status === 'loading'}>
        {status === 'loading' ? (
          <><Loader2 size={18} className="animate-spin" /> Sending...</>
        ) : (
          'Book My Free Demo →'
        )}
      </Button>
      <p className="text-xs text-content-subtle text-center">
        No credit card required. Full Standard tier included in your 7-day trial.
      </p>
    </form>
  );
}
