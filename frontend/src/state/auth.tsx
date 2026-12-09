import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { api, onUnauthorized, setCsrf } from '../lib/api'
import type { Role, User } from '../lib/types'

interface AuthCtx {
  user: User | null
  loading: boolean
  login: (email: string, password: string) => Promise<void>
  logout: () => Promise<void>
  can: (...roles: Role[]) => boolean
  isStaff: boolean
}
const Ctx = createContext<AuthCtx | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    const ac = new AbortController()
    api
      .get<{ user: User; csrf: string }>('/auth/me', { signal: ac.signal, quiet: true })
      .then((r) => {
        setCsrf(r.csrf)
        setUser(r.user)
      })
      .catch(() => {})
      .finally(() => !ac.signal.aborted && setLoading(false))
    onUnauthorized(() => setUser(null))
    return () => {
      ac.abort()
      onUnauthorized(null)
    }
  }, [])

  const login = useCallback(async (email: string, password: string) => {
    const r = await api.post<{ user: User; csrf: string }>('/auth/login', { email, password }, { quiet: true })
    setCsrf(r.csrf)
    setUser(r.user)
  }, [])
  const logout = useCallback(async () => {
    await api.post('/auth/logout', {}, { quiet: true }).catch(() => {})
    setCsrf('')
    setUser(null)
  }, [])

  const value = useMemo<AuthCtx>(
    () => ({
      user,
      loading,
      login,
      logout,
      can: (...roles) => !!user && roles.includes(user.role),
      isStaff: !!user && (user.role === 'admin' || user.role === 'coordinator'),
    }),
    [user, loading, login, logout],
  )
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export function useAuth() {
  const c = useContext(Ctx)
  if (!c) throw new Error('useAuth must be used inside AuthProvider')
  return c
}
