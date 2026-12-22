import { useState, type FormEvent } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router'
import { AudioWaveform } from 'lucide-react'
import { useAuth } from '../state/auth'
import { Button, Field } from '../components/ui'
import { ThemeToggle } from '../components/Shell'

export default function Login() {
  const { user, login } = useAuth()
  const nav = useNavigate()
  const loc = useLocation() as { state?: { from?: string } }
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  // Both boxes start read-only, so Chrome cannot fill a saved login into them when the page opens.
  // The first click, tap or Tab into either box unlocks both: Chrome then shows its list of saved
  // logins, and picking one fills the email and the password together.
  const [locked, setLocked] = useState(true)
  const unlock = () => setLocked(false)
  if (user) return <Navigate to={user.role === 'linguist' ? '/work' : (loc.state?.from ?? '/')} replace />
  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setErr('')
    try {
      await login(email.trim(), password)
      nav(loc.state?.from ?? '/', { replace: true })
    } catch (x) {
      setErr((x as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="grid min-h-full place-items-center p-4" style={{ background: 'radial-gradient(ellipse at top, var(--kt-s3), var(--kt-s0) 60%)' }}>
      <div className="absolute right-3 top-3">
        <ThemeToggle />
      </div>
      <form onSubmit={submit} className="kt-card w-full max-w-sm p-6" aria-labelledby="login-title" style={{ boxShadow: 'var(--kt-shadow)' }}>
        <div className="mb-4 flex items-center gap-2">
          <span className="grid size-9 place-items-center rounded-r2 bg-accent text-white">
            <AudioWaveform size={20} />
          </span>
          <h1 id="login-title" className="m-0 font-display text-xl font-semibold">
            Noun Dubbing Studio
          </h1>
        </div>
        <p className="mt-0 text-muted">Sign in to continue.</p>
        <Field label="Email" htmlFor="email">
          <input
            id="email"
            className="kt-input"
            type="email"
            autoComplete="username"
            required
            readOnly={locked}
            onPointerDown={unlock}
            onFocus={unlock}
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </Field>
        <Field label="Password" htmlFor="password">
          <input
            id="password"
            className="kt-input"
            type="password"
            autoComplete="current-password"
            required
            readOnly={locked}
            onPointerDown={unlock}
            onFocus={unlock}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </Field>
        {err && (
          <div role="alert" className="mb-3 text-danger">
            {err}
          </div>
        )}
        <Button variant="primary" type="submit" busy={busy} className="w-full">
          Sign in
        </Button>
      </form>
    </div>
  )
}
