import { NavLink } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ScrollText, Activity, CalendarDays, CalendarClock, Clapperboard, FlaskConical, Eraser, Pause, Play, Settings, Square, Target, Tv, Wrench } from 'lucide-react'
import clsx from 'clsx'
import { api, type Job } from '../lib/api'
import type { ReactNode } from 'react'

const nav = [
  { to: '/overview', label: 'Overview', icon: Target },
  { to: '/movies', label: 'Movies', icon: Clapperboard },
  { to: '/series', label: 'Series', icon: Tv },
  { to: '/fixes', label: 'Fixes', icon: Wrench },
  { to: '/cleanup', label: 'Clean-up', icon: Eraser },
  { to: '/activity', label: 'Activity', icon: Activity },
  { to: '/logs', label: 'Logs', icon: ScrollText },
  { to: '/calendar', label: 'Calendar', icon: CalendarDays },
  { to: '/automations', label: 'Automations', icon: CalendarClock },
  { to: '/lab', label: 'Lab', icon: FlaskConical },
  { to: '/settings', label: 'Settings', icon: Settings },
]

export default function Layout({ children, connected }: { children: ReactNode; connected: boolean }) {
  const inbox = useQuery({ queryKey: ['inbox'], queryFn: () => api<{ total: number }>('/inbox'), refetchInterval: 60000 })
  const fixes = inbox.data?.total ?? 0
  return (
    <div className="flex min-h-screen">
      <aside className="fixed inset-y-0 left-0 z-30 flex w-56 flex-col border-r border-zinc-800/80 bg-zinc-900/60 backdrop-blur">
        <div className="flex items-center gap-2.5 px-5 py-5">
          <img src="/favicon.svg" className="h-8 w-8" alt="" />
          <span className="text-lg font-semibold tracking-tight">Curatarr</span>
        </div>
        <nav className="flex flex-col gap-1 px-3">
          {nav.map(({ to, label, icon: Icon }) => (
            <NavLink key={to} to={to} className={({ isActive }) => clsx(
              'flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition',
              isActive ? 'bg-amber-500/15 text-amber-400' : 'text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100')}>
              <Icon size={18} />{label}
              {to === '/fixes' && fixes > 0 && <span className="ml-auto rounded-full bg-amber-500/20 px-1.5 text-[11px] text-amber-300">{fixes}</span>}
            </NavLink>
          ))}
        </nav>
        <div className="mt-auto space-y-3 p-4">
          <RunningJobs />
          <div className="flex items-center gap-2 text-xs text-zinc-500">
            <span className={clsx('h-2 w-2 rounded-full', connected ? 'bg-emerald-500' : 'bg-red-500 animate-pulse')} />
            {connected ? 'Live' : 'Reconnecting…'}
          </div>
        </div>
      </aside>
      <main className="ml-56 flex-1 min-w-0">{children}</main>
    </div>
  )
}

function RunningJobs() {
  const { data } = useQuery({ queryKey: ['jobs'], queryFn: () => api<Job[]>('/jobs') })
  const running = (data ?? []).filter((j) => j.status === 'running' || j.status === 'paused')
  if (!running.length) return null
  return (
    <div className="space-y-2">
      {running.map((j) => <JobPill key={j.id} job={j} />)}
    </div>
  )
}

export function JobPill({ job }: { job: Job }) {
  const pct = job.total ? Math.round(job.progress * 100) : null
  const paused = job.status === 'paused'
  const act = (a: string) => api(`/jobs/${job.id}/${a}`, { method: 'POST' }).catch(() => {})
  return (
    <div className="rounded-lg border border-zinc-800 bg-zinc-900 p-2.5 text-xs">
      <div className="flex items-center justify-between gap-2">
        <span className="truncate font-medium text-zinc-200">{job.title}</span>
        <span className="flex shrink-0 items-center gap-1">
          <button title={paused ? 'Resume' : 'Pause'} onClick={() => act(paused ? 'resume' : 'pause')}
            className="rounded p-0.5 text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100">{paused ? <Play size={13} /> : <Pause size={13} />}</button>
          <button title="Stop" onClick={() => act('stop')} className="rounded p-0.5 text-zinc-500 hover:bg-zinc-800 hover:text-red-400"><Square size={12} /></button>
        </span>
      </div>
      <div className="mt-1.5 h-1 overflow-hidden rounded bg-zinc-800">
        <div className={clsx('h-full transition-all', paused ? 'bg-zinc-500' : 'bg-amber-500', pct === null && !paused && 'w-1/3 animate-pulse')}
          style={pct !== null ? { width: `${pct}%` } : undefined} />
      </div>
      <div className="mt-1 truncate text-zinc-500">{paused ? 'Paused' : job.message ?? 'Starting…'}{pct !== null && ` · ${pct}%`}</div>
    </div>
  )
}
