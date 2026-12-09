import { Suspense, useEffect, type ReactNode } from 'react'
import { NavLink, Outlet, useNavigate } from 'react-router'
import { AudioWaveform, FlaskConical, Folder, Keyboard, LogOut, Mic2, Moon, Shield, Sun, Users } from 'lucide-react'
import { useAuth } from '../state/auth'
import { toggleTheme, useTheme } from '../state/theme'
import { Button, Skeleton } from './ui'
import { syncKeymapFromServer } from '../keyboard/keymap'

const link = ({ isActive }: { isActive: boolean }) =>
  `flex items-center gap-1.5 rounded-r2 px-3 py-1.5 font-medium no-underline ${isActive ? 'bg-s4 text-text' : 'text-muted hover:bg-s3 hover:text-text'}`

export function PageFallback() {
  return (
    <div className="mx-auto max-w-6xl space-y-3 p-6" aria-busy="true" aria-label="Loading page">
      <Skeleton className="h-8 w-60" />
      <Skeleton className="h-32 w-full" />
      <Skeleton className="h-32 w-full" />
    </div>
  )
}

export function ThemeToggle() {
  const t = useTheme()
  return (
    <Button variant="ghost" icon aria-label={t === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'} onClick={toggleTheme}>
      {t === 'dark' ? <Sun size={16} /> : <Moon size={16} />}
    </Button>
  )
}

export function UserMenu() {
  const { user, logout } = useAuth()
  const nav = useNavigate()
  return (
    <div className="flex items-center gap-1">
      <ThemeToggle />
      <Button variant="ghost" icon aria-label="Keyboard settings" title="Keyboard settings" onClick={() => nav('/settings/keyboard')}>
        <Keyboard size={16} />
      </Button>
      <span className="hidden px-2 text-xs text-muted sm:inline" title={user?.email}>
        {user?.name || user?.email} <span className="kt-badge ml-1">{user?.role}</span>
      </span>
      <Button
        variant="ghost"
        icon
        aria-label="Sign out"
        onClick={async () => {
          await logout()
          nav('/login')
        }}
      >
        <LogOut size={16} />
      </Button>
    </div>
  )
}

export default function Shell({ children }: { children?: ReactNode }) {
  const { user, isStaff, can } = useAuth()
  useEffect(() => {
    const ac = new AbortController()
    syncKeymapFromServer(ac.signal)
    return () => ac.abort()
  }, [user?.id])
  return (
    <div className="flex min-h-full flex-col">
      <a href="#main" className="skip-link">
        Skip to content
      </a>
      <header className="sticky top-0 z-30 flex items-center gap-3 border-b border-s4 bg-s1 px-4 py-2">
        <NavLink to="/" className="flex items-center gap-2 text-text no-underline" aria-label="Noun Dubbing Studio home">
          <span className="grid size-7 place-items-center rounded-r2 bg-accent text-white">
            <AudioWaveform size={16} />
          </span>
          <span className="hidden font-display text-[15px] font-semibold sm:inline">Noun Dubbing Studio</span>
        </NavLink>
        <nav aria-label="Main" className="ml-2 flex flex-1 items-center gap-1 overflow-x-auto">
          <NavLink to="/" end className={link}>
            <Folder size={15} aria-hidden /> <span>Projects</span>
          </NavLink>
          <NavLink to="/voices" className={link}>
            <Mic2 size={15} aria-hidden /> <span>Voices</span>
          </NavLink>
          {isStaff && (
            <NavLink to="/labs" className={link}>
              <FlaskConical size={15} aria-hidden /> <span>Labs</span>
            </NavLink>
          )}
          {can('admin', 'coordinator') && (
            <NavLink to="/admin" className={link}>
              <Shield size={15} aria-hidden /> <span>Admin</span>
            </NavLink>
          )}
          {can('linguist') && (
            <NavLink to="/work" className={link}>
              <Users size={15} aria-hidden /> <span>My queue</span>
            </NavLink>
          )}
        </nav>
        <UserMenu />
      </header>
      <main id="main" className="flex-1">
        <Suspense fallback={<PageFallback />}>{children ?? <Outlet />}</Suspense>
      </main>
    </div>
  )
}
