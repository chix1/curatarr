import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import clsx from 'clsx'
import { api, timeAgo, type Activity, type Job } from '../lib/api'
import ActivityList from '../components/ActivityList'
import { JobPill } from '../components/Layout'
import { Badge } from '../components/Badges'

const LEVELS = ['all', 'warning', 'error'] as const

export default function ActivityPage() {
  const [level, setLevel] = useState<(typeof LEVELS)[number]>('all')
  const [params] = useSearchParams()
  const jobFilter = Number(params.get('job')) || null
  const jobs = useQuery({ queryKey: ['jobs'], queryFn: () => api<Job[]>('/jobs') })
  const log = useQuery({ queryKey: ['activity', null, jobFilter], queryFn: () => api<Activity[]>(`/activity?limit=300${jobFilter ? `&job_id=${jobFilter}` : ''}`) })
  const rows = (log.data ?? []).filter((a) => level === 'all' || a.level === level)
  const running = (jobs.data ?? []).filter((j) => j.status === 'running' || j.status === 'paused')
  const finished = (jobs.data ?? []).filter((j) => j.status !== 'running' && j.status !== 'paused').slice(0, 10)

  return (
    <div className="grid gap-8 px-8 py-6 xl:grid-cols-[1fr_22rem]">
      <section>
        <div className="flex items-center justify-between">
          <h1 className="text-2xl font-semibold">Activity</h1>
          <div className="flex gap-1 rounded-lg border border-zinc-800 bg-zinc-900 p-1">
            {LEVELS.map((l) => (
              <button key={l} onClick={() => setLevel(l)} className={clsx('rounded-md px-3 py-1 text-xs font-medium capitalize',
                level === l ? 'bg-zinc-700 text-zinc-100' : 'text-zinc-400 hover:text-zinc-200')}>{l === 'all' ? 'All' : l + 's'}</button>
            ))}
          </div>
        </div>
        <p className="mt-1 text-sm text-zinc-500">Every request Curatarr makes to Plex, Radarr, Sonarr and the other programs, as it happens.
          {' '}<Link to={jobFilter ? `/logs?job=${jobFilter}&level=debug` : '/logs'} className="text-amber-400/80 hover:text-amber-300">Full log with timings →</Link></p>
        {jobFilter && (
          <p className="mt-2 text-sm text-amber-300">Showing one job: {(jobs.data ?? []).find((j) => j.id === jobFilter)?.title ?? `#${jobFilter}`} · <Link to="/activity" className="underline">show everything</Link></p>
        )}
        <div className="mt-4"><ActivityList rows={rows} /></div>
      </section>
      <aside className="space-y-6">
        <div>
          <h2 className="mb-2 text-sm font-semibold text-zinc-300">Running</h2>
          {running.length ? <div className="space-y-2">{running.map((j) => <JobPill key={j.id} job={j} />)}</div>
            : <p className="text-sm text-zinc-500">Nothing running.</p>}
        </div>
        <div>
          <h2 className="mb-2 text-sm font-semibold text-zinc-300">Recent jobs</h2>
          <ul className="space-y-2">
            {finished.map((j) => (
              <li key={j.id} className="rounded-lg border border-zinc-800 bg-zinc-900/50 p-2.5 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-zinc-200">{j.title}</span>
                  <Badge tone={j.status === 'done' ? 'good' : j.status === 'failed' ? 'bad' : 'neutral'}>{j.status}</Badge>
                </div>
                <div className="mt-1 text-zinc-500">{j.message} · {timeAgo(j.finished_at)}</div>
              </li>
            ))}
          </ul>
        </div>
      </aside>
    </div>
  )
}
