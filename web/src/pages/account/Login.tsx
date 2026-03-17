import { useState } from 'react';
import { Link } from 'react-router-dom';
import { Card } from '@/components/ui/Card';
import { Input } from '@/components/ui/Input';
import { Button } from '@/components/ui/Button';
import { Logo } from '@/components/ui/Logo';
import { Loader2, Eye, EyeOff } from 'lucide-react';

export function Login() {
  const [status, setStatus] = useState<'idle' | 'loading' | 'error'>('idle');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState('');

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setStatus('loading');
    setError('');

    const form = e.currentTarget;
    const data = new FormData(form);
    const payload = Object.fromEntries(data.entries());

    try {
      const apiUrl = import.meta.env.VITE_API_URL as string | undefined;
      if (apiUrl) {
        const res = await fetch(`${apiUrl}/api/auth/login`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });

        if (!res.ok) {
          setError('Invalid email or password. Please try again.');
          setStatus('error');
          return;
        }

        const result = await res.json() as { token: string };
        localStorage.setItem('sentinel-token', result.token);
        window.location.href = apiUrl;
      } else {
        setError('Dashboard URL not configured. Contact your administrator.');
        setStatus('error');
      }
    } catch {
      setError('Unable to connect. Please check your connection and try again.');
      setStatus('error');
    }
  }

  return (
    <div className="min-h-screen bg-surface flex items-center justify-center px-5 pt-20">
      <Card padding="lg" className="max-w-md w-full shadow-elevated">
        <div className="flex justify-center mb-6">
          <Logo size="lg" />
        </div>
        <h2 className="font-heading text-xl font-semibold text-content text-center mb-1">Sign In</h2>
        <p className="text-sm text-content-muted text-center mb-6">
          Access your Sentinel dashboard.
        </p>

        {error && (
          <div className="mb-4 p-3 rounded-xl bg-red-50 border border-red-200 text-sm text-red-700">
            {error}
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4">
          <Input name="email" type="email" placeholder="Email address" required />
          <div className="relative">
            <Input
              name="password"
              type={showPassword ? 'text' : 'password'}
              placeholder="Password"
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
          <Button type="submit" className="w-full" disabled={status === 'loading'}>
            {status === 'loading' ? (
              <><Loader2 size={18} className="animate-spin" /> Signing in...</>
            ) : (
              'Sign In'
            )}
          </Button>
        </form>

        <p className="text-xs text-content-subtle text-center mt-6">
          Don't have an account?{' '}
          <Link to="/account/signup" className="text-accent-blue hover:text-accent-blue-light no-underline font-medium">
            Create one
          </Link>
        </p>
      </Card>
    </div>
  );
}
