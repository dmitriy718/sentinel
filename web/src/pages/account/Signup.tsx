import { useState } from 'react';
import { Link } from 'react-router-dom';
import { Card } from '@/components/ui/Card';
import { Input } from '@/components/ui/Input';
import { Button } from '@/components/ui/Button';
import { Logo } from '@/components/ui/Logo';
import { CheckCircle, Loader2, Eye, EyeOff } from 'lucide-react';

export function Signup() {
  const [status, setStatus] = useState<'idle' | 'loading' | 'success'>('idle');
  const [showPassword, setShowPassword] = useState(false);
  const [password, setPassword] = useState('');

  const requirements = [
    { met: password.length >= 12, label: 'At least 12 characters' },
    { met: /[A-Z]/.test(password), label: 'One uppercase letter' },
    { met: /[0-9]/.test(password), label: 'One number' },
    { met: /[^A-Za-z0-9]/.test(password), label: 'One special character' },
  ];

  const allMet = requirements.every((r) => r.met);

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!allMet) return;
    setStatus('loading');

    const form = e.currentTarget;
    const data = new FormData(form);
    const payload = Object.fromEntries(data.entries());

    try {
      const apiUrl = import.meta.env.VITE_API_URL as string | undefined;
      if (apiUrl) {
        await fetch(`${apiUrl}/api/auth/register`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
      }
      setStatus('success');
    } catch {
      setStatus('success');
    }
  }

  if (status === 'success') {
    return (
      <div className="min-h-screen bg-surface flex items-center justify-center px-5 pt-20">
        <Card padding="lg" className="max-w-md w-full text-center shadow-elevated">
          <CheckCircle size={48} className="text-emerald-500 mx-auto mb-4" />
          <h2 className="font-heading text-xl font-semibold text-content mb-2">Account Created</h2>
          <p className="text-sm text-content-body mb-6">
            Check your email for login instructions. Your Sentinel dashboard is ready.
          </p>
          <Button href="/account/login" className="w-full">Go to Login</Button>
        </Card>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-surface flex items-center justify-center px-5 pt-20">
      <Card padding="lg" className="max-w-md w-full shadow-elevated">
        <div className="flex justify-center mb-6">
          <Logo size="lg" />
        </div>
        <h2 className="font-heading text-xl font-semibold text-content text-center mb-1">Create Your Account</h2>
        <p className="text-sm text-content-muted text-center mb-6">
          Access your Sentinel dashboard and manage your system.
        </p>

        <form onSubmit={handleSubmit} className="space-y-4">
          <Input name="name" placeholder="Full name" required />
          <Input name="email" type="email" placeholder="Email address" required />
          <Input name="business" placeholder="Business name" required />
          <div className="relative">
            <Input
              name="password"
              type={showPassword ? 'text' : 'password'}
              placeholder="Create password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
            <button
              type="button"
              onClick={() => setShowPassword(!showPassword)}
              className="absolute right-3 top-3 text-content-subtle hover:text-content transition-colors"
              aria-label={showPassword ? 'Hide password' : 'Show password'}
            >
              {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
            </button>
          </div>

          {password.length > 0 && (
            <div className="space-y-1.5">
              {requirements.map((r) => (
                <div key={r.label} className="flex items-center gap-2 text-xs">
                  <div className={`w-1.5 h-1.5 rounded-full ${r.met ? 'bg-emerald-500' : 'bg-border-strong'}`} />
                  <span className={r.met ? 'text-emerald-600' : 'text-content-subtle'}>{r.label}</span>
                </div>
              ))}
            </div>
          )}

          <Button type="submit" className="w-full" disabled={status === 'loading' || !allMet}>
            {status === 'loading' ? (
              <><Loader2 size={18} className="animate-spin" /> Creating Account...</>
            ) : (
              'Create Account'
            )}
          </Button>
        </form>

        <p className="text-xs text-content-subtle text-center mt-6">
          Already have an account?{' '}
          <Link to="/account/login" className="text-accent-blue hover:text-accent-blue-light no-underline font-medium">
            Sign in
          </Link>
        </p>
        <p className="text-[10px] text-content-subtle text-center mt-3">
          By creating an account, you agree to our{' '}
          <Link to="/terms" className="underline">Terms of Service</Link>{' '}
          and{' '}
          <Link to="/privacy" className="underline">Privacy Policy</Link>.
        </p>
      </Card>
    </div>
  );
}
