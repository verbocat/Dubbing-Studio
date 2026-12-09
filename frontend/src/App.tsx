import { lazy, Suspense, useEffect } from 'react'
import { Navigate, Route, Routes, useLocation } from 'react-router'
import { AuthProvider, useAuth } from './state/auth'
import { UiHost, toast } from './state/ui'
import { onApiError } from './lib/api'
import Shell, { PageFallback } from './components/Shell'
import { ShortcutHost } from './keyboard/dispatcher'
import { GlobalOverlays } from './keyboard/Overlays'
import Login from './pages/Login'

const Dashboard = lazy(() => import('./pages/Dashboard'))
const NewProject = lazy(() => import('./pages/NewProject'))
const Processing = lazy(() => import('./pages/Processing'))
const Studio = lazy(() => import('./studio/Studio'))
const Linguist = lazy(() => import('./pages/Linguist'))
const Voices = lazy(() => import('./pages/Voices'))
const CastSheet = lazy(() => import('./pages/CastSheet'))
const Labs = lazy(() => import('./pages/Labs'))
const Admin = lazy(() => import('./pages/Admin'))
const QcReport = lazy(() => import('./pages/QcReport'))
const KeyboardSettings = lazy(() => import('./pages/KeyboardSettings'))

function Protected({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth()
  const loc = useLocation()
  if (loading) return <PageFallback />
  if (!user) return <Navigate to="/login" replace state={{ from: loc.pathname + loc.search }} />
  return <>{children}</>
}

function HomeRoute() {
  const { user } = useAuth()
  return user?.role === 'linguist' ? <Navigate to="/work" replace /> : <Dashboard />
}

function Routed() {
  useEffect(() => {
    onApiError((e) => toast.error(e.detail))
    return () => onApiError(null)
  }, [])
  return (
    <Suspense fallback={<PageFallback />}>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route
          path="/projects/:id/studio"
          element={
            <Protected>
              <Studio />
            </Protected>
          }
        />
        <Route
          element={
            <Protected>
              <Shell />
            </Protected>
          }
        >
          <Route index element={<HomeRoute />} />
          <Route path="projects/new" element={<NewProject />} />
          <Route path="projects/:id" element={<Processing />} />
          <Route path="projects/:id/qc" element={<QcReport />} />
          <Route path="projects/:id/cast" element={<CastSheet />} />
          <Route path="work" element={<Linguist />} />
          <Route path="work/:id" element={<Linguist />} />
          <Route path="voices" element={<Voices />} />
          <Route path="labs" element={<Labs />} />
          <Route path="admin" element={<Admin />} />
          <Route path="settings/keyboard" element={<KeyboardSettings />} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Suspense>
  )
}

export default function App() {
  return (
    <AuthProvider>
      <ShortcutHost />
      <Routed />
      <GlobalOverlays />
      <UiHost />
    </AuthProvider>
  )
}
