import { Navigate, Route, Routes } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import Layout from './components/Layout'
import Library from './pages/Library'
import Overview from './pages/Overview'
import Detail from './pages/Detail'
import ActivityPage from './pages/Activity'
import Logs from './pages/Logs'
import Unmatched from './pages/Unmatched'
import Fixes from './pages/Fixes'
import FixDetails from './pages/FixDetails'
import Cleanup from './pages/Cleanup'
import Automations from './pages/Automations'
import Calendar from './pages/Calendar'
import SettingsPage from './pages/Settings'
import { lazy, Suspense } from 'react'
const Lab = lazy(() => import('./pages/Lab'))
import Subtitles from './pages/Subtitles'
import { api } from './lib/api'
import { useLiveEvents } from './lib/live'

export default function App() {
  const connected = useLiveEvents()
  const status = useQuery({ queryKey: ['status'], queryFn: () => api('/status') })

  return (
    <Layout connected={connected}>
      <Routes>
        <Route path="/" element={status.data && !status.data.configured
          ? <Navigate to="/settings" replace /> : <Navigate to="/overview" replace />} />
        <Route path="/overview" element={<Overview />} />
        <Route path="/movies" element={<Library kind="movie" />} />
        <Route path="/series" element={<Library kind="show" />} />
        <Route path="/item/:id" element={<Detail />} />
        <Route path="/subtitles" element={<Subtitles />} />
        <Route path="/unmatched" element={<Unmatched />} />
        <Route path="/fixes" element={<Fixes />} />
        <Route path="/fixes/details" element={<FixDetails />} />
        <Route path="/cleanup" element={<Cleanup />} />
        <Route path="/automations" element={<Automations />} />
        <Route path="/calendar" element={<Calendar />} />
        <Route path="/activity" element={<ActivityPage />} />
        <Route path="/logs" element={<Logs />} />
        <Route path="/curate" element={<Navigate to="/overview" replace />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="/lab" element={<Suspense fallback={null}><Lab /></Suspense>} />
      </Routes>
    </Layout>
  )
}
