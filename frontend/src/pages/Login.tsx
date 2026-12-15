import { useState, type FormEvent } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Eye, EyeOff } from 'lucide-react';
import { SentinelLogo, HorizonFooter } from '@/components/ui/Logo';
import { auth } from '@/lib/api';

export default function Login() {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError('');
    setLoading(true);

    try {
      const { data } = await auth.login(email, password);
      if (data.access_token) {
        localStorage.setItem('token', data.access_token);
      }
      navigate(data.password_change_required ? '/change-password' : '/');
    } catch (err: unknown) {
      const status = (err as { response?: { status?: number; data?: { detail?: unknown } } })?.response?.status;
      if (status === 429) {
        setError('Too many sign-in attempts. Please wait a moment and try again.');
      } else if (status === 401 || status === 403) {
        setError('Invalid email or password');
      } else {
        setError('Unable to reach Sentinel server. Check your network connection and try again.');
      }
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center px-4 noise-bg" style={{ background: '#0c111d' }}>
      {/* Grid background */}
      <div
        className="absolute inset-0 opacity-[0.03]"
        style={{
          backgroundImage: 'linear-gradient(rgba(245, 158, 11, 0.3) 1px, transparent 1px), linear-gradient(90deg, rgba(245, 158, 11, 0.3) 1px, transparent 1px)',
          backgroundSize: '60px 60px',
        }}
      />

      {/* Radial glow behind card */}
      <div
        className="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 w-[600px] h-[600px] rounded-full opacity-[0.06]"
        style={{ background: 'radial-gradient(circle, #f59e0b, transparent 70%)' }}
      />

      <div className="relative w-full max-w-md">
        <div className="glass-card p-8 glow-amber">
          <div className="text-center mb-8">
            <div className="flex justify-center mb-4">
              <SentinelLogo size="lg" showText={false} />
            </div>
            <h1 className="font-display text-2xl font-bold text-white tracking-tight">Sentinel</h1>
            <p className="font-display text-sm font-medium tracking-wider uppercase mt-1" style={{ color: '#f59e0b' }}>
              by Horizon
            </p>
            <p className="text-slate-500 text-xs mt-3">Edge AI Surveillance & Analytics</p>
          </div>

          <form onSubmit={handleSubmit} className="space-y-5">
            {searchParams.get('password-changed') === '1' && (
              <div
                role="status"
                className="text-sm px-4 py-2.5 rounded-lg text-emerald-300"
                style={{ background: 'rgba(52, 211, 153, 0.08)', border: '1px solid rgba(52, 211, 153, 0.15)' }}
              >
                Password changed. Sign in with your new password.
              </div>
            )}
            <div>
              <label htmlFor="login-email" className="section-label mb-2 block">Email</label>
              <input
                id="login-email"
                name="email"
                type="email"
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="input-field"
                placeholder="admin@sentinel.com"
                required
              />
            </div>
            <div>
              <label htmlFor="login-password" className="section-label mb-2 block">Password</label>
              <div className="relative">
                <input
                  id="login-password"
                  name="password"
                  type={showPassword ? 'text' : 'password'}
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  className="input-field pr-10"
                  placeholder="Enter your password"
                  required
                />
                <button
                  type="button"
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  aria-pressed={showPassword}
                  onClick={() => setShowPassword(!showPassword)}
                  className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-200 transition-colors"
                >
                  {showPassword ? <EyeOff className="w-4 h-4" aria-hidden="true" /> : <Eye className="w-4 h-4" aria-hidden="true" />}
                </button>
              </div>
            </div>

            {error && (
              <div
                role="alert"
                className="animate-slide-in-up text-sm px-4 py-2.5 rounded-lg"
                style={{ background: 'rgba(239, 68, 68, 0.08)', border: '1px solid rgba(239, 68, 68, 0.15)', color: '#fca5a5' }}
              >
                {error}
              </div>
            )}

            <button
              type="submit"
              disabled={loading}
              className="btn-primary w-full py-3 text-sm"
            >
              {loading ? (
                <span className="flex items-center justify-center gap-2">
                  <span className="w-4 h-4 border-2 border-black/20 border-t-black rounded-full animate-spin" />
                  Signing in...
                </span>
              ) : (
                'Sign In'
              )}
            </button>
          </form>

          <div className="mt-8">
            <HorizonFooter />
          </div>
        </div>
      </div>
    </div>
  );
}
