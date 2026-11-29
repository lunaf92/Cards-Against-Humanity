import { useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAuthStore } from '../stores/authStore'

const errorText = (err: unknown) => (err instanceof Error ? err.message : 'Something went wrong')

// Account settings: the name other players see (also your login) and your password.
export default function SettingsPage() {
  const navigate = useNavigate()
  const user = useAuthStore((s) => s.user)
  const updateProfile = useAuthStore((s) => s.updateProfile)
  const logout = useAuthStore((s) => s.logout)

  return (
    <main className="screen settings">
      <header className="topbar">
        <button className="btn ghost small" onClick={() => navigate('/')}>
          ← Home
        </button>
        <span className="grow center">
          <strong>Settings</strong>
        </span>
        <span className="topbar-spacer" />
      </header>

      <NameForm current={user?.username ?? ''} save={(username) => updateProfile({ username })} />
      <PasswordForm save={(current_password, password) => updateProfile({ current_password, password })} />

      <button className="btn ghost" onClick={() => void logout()}>
        Sign out
      </button>
    </main>
  )
}

function NameForm({ current, save }: { current: string; save: (name: string) => Promise<void> }) {
  const [name, setName] = useState(current)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null)
  const trimmed = name.trim()

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setMessage(null)
    try {
      await save(trimmed)
      setMessage({ ok: true, text: 'Name saved. Use it to sign in from now on.' })
    } catch (err) {
      setMessage({ ok: false, text: errorText(err) })
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="panel stack" onSubmit={submit}>
      <label className="field">
        <span>Your name</span>
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          minLength={3}
          maxLength={50}
          autoComplete="username"
          required
        />
      </label>
      <p className="muted hint">Other players see this name. You also sign in with it.</p>
      {message && (
        <p className={message.ok ? 'success' : 'error'} role={message.ok ? 'status' : 'alert'}>
          {message.text}
        </p>
      )}
      <button className="btn primary" disabled={busy || trimmed.length < 3 || trimmed === current}>
        Save name
      </button>
    </form>
  )
}

function PasswordForm({ save }: { save: (current: string, next: string) => Promise<void> }) {
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setMessage(null)
    try {
      await save(current, next)
      setCurrent('')
      setNext('')
      setMessage({ ok: true, text: 'Password changed.' })
    } catch (err) {
      setMessage({ ok: false, text: errorText(err) })
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="panel stack" onSubmit={submit}>
      <label className="field">
        <span>Current password</span>
        <input
          type="password"
          value={current}
          onChange={(e) => setCurrent(e.target.value)}
          autoComplete="current-password"
          required
        />
      </label>
      <label className="field">
        <span>New password</span>
        <input
          type="password"
          value={next}
          onChange={(e) => setNext(e.target.value)}
          minLength={8}
          maxLength={72}
          autoComplete="new-password"
          required
        />
      </label>
      {message && (
        <p className={message.ok ? 'success' : 'error'} role={message.ok ? 'status' : 'alert'}>
          {message.text}
        </p>
      )}
      <button className="btn secondary" disabled={busy || !current || next.length < 8}>
        Change password
      </button>
    </form>
  )
}
