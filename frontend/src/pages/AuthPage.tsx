import { useId, useState, type FormEvent } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { AlertCircle, Eye, EyeOff } from 'lucide-react'
import { useAuthStore } from '@/store/authStore'
import { authApi } from '@/api/auth'
import { Button, IconButton, Input } from '@/ui'

type Mode = 'login' | 'signup'

/** Sign in and sign up: one form, signup creates the account and then signs in. */
export default function AuthPage() {
  const [mode, setMode] = useState<Mode>('login')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [email, setEmail] = useState('')
  const [showPw, setShowPw] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const setAuth = useAuthStore(s => s.setAuth)
  const queryClient = useQueryClient()
  const ids = { user: useId(), email: useId(), pw: useId() }

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    setLoading(true)
    try {
      if (mode === 'signup') {
        if (!email) { setError('Email is required for signup'); setLoading(false); return }
        await authApi.signup({ username, password, email })
      }
      // Login sends form-encoded data (OAuth2PasswordRequestForm)
      const res = await authApi.login(username, password)
      queryClient.clear()
      setAuth(res.access_token, username, res.expires_in, res.refresh_token)
    } catch (err: unknown) {
      const msg = (err as { detail?: string })?.detail ?? 'Authentication failed'
      setError(typeof msg === 'string' ? msg : 'Authentication failed')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="u-auth">
      <div className="u-auth-card">
        <img src="/eva-main-no-underline.svg" alt="EVA" className="u-auth-logo" />

        <div className="u-seg u-auth-tabs" role="tablist" aria-label="Sign in or sign up">
          {(['login', 'signup'] as Mode[]).map(m => (
            <button key={m} type="button" role="tab" aria-selected={mode === m} aria-pressed={mode === m} onClick={() => { setMode(m); setError(null) }}>
              {m === 'login' ? 'Sign In' : 'Sign Up'}
            </button>
          ))}
        </div>

        <form onSubmit={handleSubmit} className="u-auth-form">
          <label className="u-auth-field" htmlFor={ids.user}>
            <span>Username</span>
            <Input id={ids.user} type="text" value={username} onChange={e => setUsername(e.target.value)} required autoFocus autoComplete="username" placeholder="your_username" />
          </label>

          {mode === 'signup' && (
            <label className="u-auth-field" htmlFor={ids.email}>
              <span>Email</span>
              <Input id={ids.email} type="email" value={email} onChange={e => setEmail(e.target.value)} required autoComplete="email" placeholder="you@example.com" />
            </label>
          )}

          <label className="u-auth-field" htmlFor={ids.pw}>
            <span>Password</span>
            <span className="u-auth-pw">
              <Input id={ids.pw} type={showPw ? 'text' : 'password'} value={password} onChange={e => setPassword(e.target.value)} required
                autoComplete={mode === 'login' ? 'current-password' : 'new-password'} placeholder="••••••••" />
              <IconButton label={showPw ? 'Hide password' : 'Show password'} onClick={() => setShowPw(v => !v)}>{showPw ? <EyeOff size={15} /> : <Eye size={15} />}</IconButton>
            </span>
          </label>

          {error && (
            <div className="u-acard u-bad" role="alert" style={{ margin: 0 }}>
              <span className="u-aico"><AlertCircle size={14} /></span>
              <div className="u-grow"><div className="u-adesc" style={{ color: 'var(--text)' }}>{error}</div></div>
            </div>
          )}

          <Button type="submit" variant="primary" loading={loading} style={{ width: '100%' }}>{mode === 'login' ? 'Sign In' : 'Create Account'}</Button>
        </form>
      </div>
    </div>
  )
}
