import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { Check, Eye, EyeOff, KeyRound, Loader2, LogOut, ShieldCheck, X } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { HorizonFooter, SentinelLogo } from '@/components/ui/Logo'
import { auth, settings } from '@/lib/api'
import {
  checkPasswordPolicy,
  passwordPolicyIsValid,
  PASSWORD_RULE_LABELS,
} from '@/lib/passwordPolicy'

export default function ForcePasswordChange() {
  const navigate = useNavigate()
  const [checking, setChecking] = useState(true)
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [showPasswords, setShowPasswords] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const checks = useMemo(() => checkPasswordPolicy(newPassword), [newPassword])
  const passwordsMatch = newPassword.length > 0 && newPassword === confirmation
  const canSubmit = (
    currentPassword.length > 0
    && passwordPolicyIsValid(checks)
    && passwordsMatch
    && !saving
  )

  useEffect(() => {
    let active = true
    auth.me()
      .then(({ data }) => {
        if (!active) return
        if (!data.password_change_required) {
          navigate('/', { replace: true })
          return
        }
        setChecking(false)
      })
      .catch(() => {
        if (active) navigate('/login', { replace: true })
      })
    return () => {
      active = false
    }
  }, [navigate])

  useEffect(() => {
    const hasInput = Boolean(currentPassword || newPassword || confirmation)
    if (!hasInput) return
    const warnBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', warnBeforeUnload)
    return () => window.removeEventListener('beforeunload', warnBeforeUnload)
  }, [confirmation, currentPassword, newPassword])

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault()
    if (!canSubmit) return
    setSaving(true)
    setError('')
    try {
      await settings.changePassword(currentPassword, newPassword)
      navigate('/login?password-changed=1', { replace: true })
    } catch (caught: unknown) {
      const requestError = caught as {
        response?: { data?: { detail?: string } }
        message?: string
      }
      setError(
        requestError.response?.data?.detail
        || requestError.message
        || 'The password could not be changed',
      )
    } finally {
      setSaving(false)
    }
  }

  const handleLogout = async () => {
    try {
      await auth.logout()
    } finally {
      navigate('/login', { replace: true })
    }
  }

  if (checking) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-slate-950 text-slate-400">
        Verifying account security...
      </div>
    )
  }

  return (
    <div className="min-h-screen flex items-center justify-center px-4 py-10 noise-bg" style={{ background: '#0c111d' }}>
      <div
        className="fixed inset-0 opacity-[0.03]"
        style={{
          backgroundImage: 'linear-gradient(rgba(245, 158, 11, 0.3) 1px, transparent 1px), linear-gradient(90deg, rgba(245, 158, 11, 0.3) 1px, transparent 1px)',
          backgroundSize: '60px 60px',
        }}
      />
      <main className="relative w-full max-w-2xl">
        <div className="glass-card p-6 sm:p-8 glow-amber">
          <div className="flex items-start justify-between gap-4 mb-7">
            <div className="flex items-center gap-4">
              <SentinelLogo size="md" showText={false} />
              <div>
                <p className="section-label text-horizon-400">Required security step</p>
                <h1 className="font-display text-2xl font-bold text-white mt-1">
                  Replace your temporary password
                </h1>
              </div>
            </div>
            <ShieldCheck className="w-8 h-8 text-horizon-400 flex-shrink-0" />
          </div>

          <div
            className="rounded-xl p-4 mb-6 text-sm text-slate-300"
            style={{ background: 'rgba(245, 158, 11, 0.06)', border: '1px solid rgba(245, 158, 11, 0.16)' }}
          >
            Your assigned password only unlocks this security screen. Sentinel will keep
            the dashboard and protected APIs locked until you create a private password.
          </div>

          <form onSubmit={handleSubmit} className="space-y-5">
            <div>
              <label htmlFor="forced-current-password" className="section-label mb-2 block">
                Temporary password
              </label>
              <input
                id="forced-current-password"
                type={showPasswords ? 'text' : 'password'}
                autoComplete="current-password"
                value={currentPassword}
                onChange={(event) => setCurrentPassword(event.target.value)}
                className="input-field"
                placeholder="Enter the password you were assigned"
                required
              />
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div>
                <label htmlFor="forced-new-password" className="section-label mb-2 block">
                  New password
                </label>
                <input
                  id="forced-new-password"
                  type={showPasswords ? 'text' : 'password'}
                  autoComplete="new-password"
                  value={newPassword}
                  onChange={(event) => setNewPassword(event.target.value)}
                  className="input-field"
                  placeholder="Create a private password"
                  required
                />
              </div>
              <div>
                <label htmlFor="forced-confirm-password" className="section-label mb-2 block">
                  Confirm new password
                </label>
                <input
                  id="forced-confirm-password"
                  type={showPasswords ? 'text' : 'password'}
                  autoComplete="new-password"
                  value={confirmation}
                  onChange={(event) => setConfirmation(event.target.value)}
                  className="input-field"
                  placeholder="Enter it again"
                  required
                />
              </div>
            </div>

            <button
              type="button"
              onClick={() => setShowPasswords((visible) => !visible)}
              className="text-xs text-slate-400 hover:text-slate-200 flex items-center gap-2"
            >
              {showPasswords ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
              {showPasswords ? 'Hide passwords' : 'Show passwords'}
            </button>

            <div className="rounded-xl p-4 grid grid-cols-1 sm:grid-cols-2 gap-2 bg-slate-950/40 border border-slate-800">
              {PASSWORD_RULE_LABELS.map((rule) => (
                <div key={rule.key} className="flex items-start gap-2 text-xs">
                  {checks[rule.key]
                    ? <Check className="w-4 h-4 text-emerald-400 flex-shrink-0" />
                    : <X className="w-4 h-4 text-slate-600 flex-shrink-0" />}
                  <span className={checks[rule.key] ? 'text-emerald-300' : 'text-slate-500'}>
                    {rule.label}
                  </span>
                </div>
              ))}
              <div className="flex items-start gap-2 text-xs sm:col-span-2">
                {passwordsMatch
                  ? <Check className="w-4 h-4 text-emerald-400 flex-shrink-0" />
                  : <X className="w-4 h-4 text-slate-600 flex-shrink-0" />}
                <span className={passwordsMatch ? 'text-emerald-300' : 'text-slate-500'}>
                  Both new-password entries match
                </span>
              </div>
            </div>

            {error && (
              <div role="alert" className="rounded-lg px-4 py-3 text-sm text-red-300 bg-red-500/10 border border-red-500/20">
                {error}
              </div>
            )}

            <div className="flex flex-col-reverse sm:flex-row sm:items-center sm:justify-between gap-3 pt-1">
              <button
                type="button"
                onClick={() => void handleLogout()}
                className="btn-ghost text-xs flex items-center justify-center gap-2"
              >
                <LogOut className="w-4 h-4" /> Sign out
              </button>
              <button
                type="submit"
                disabled={!canSubmit}
                className="btn-primary py-2.5 px-5 text-sm flex items-center justify-center gap-2 disabled:opacity-50"
              >
                {saving ? <Loader2 className="w-4 h-4 animate-spin" /> : <KeyRound className="w-4 h-4" />}
                {saving ? 'Securing account...' : 'Change password and continue'}
              </button>
            </div>
          </form>

          <div className="mt-8">
            <HorizonFooter />
          </div>
        </div>
      </main>
    </div>
  )
}
