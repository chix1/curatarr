import { useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight, HardDrive, Pencil, Play, ScrollText, X } from 'lucide-react'
import clsx from 'clsx'
import { api } from '../lib/api'
import { describeSchedule, type Automation, type JobType } from '../lib/schedule'

type Ran = { id: number; kind: string; title: string; status: string; message?: string; automation_id?: number | null
  item_id?: number | null; started_at: string; finished_at?: string; total?: number | null; done: number }
type Data = { automations: Automation[]; job_types: JobType[]; planned: { automation_id: number; at: string }[]; ran: Ran[] }
type Selected = { type: 'automation'; id: number } | { type: 'job'; job: Ran }

const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
const statusTone: Record<string, string> = {
  done: 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30', failed: 'bg-red-500/15 text-red-300 ring-red-500/30',
  cancelled: 'bg-zinc-700/50 text-zinc-300 ring-zinc-600', running: 'bg-amber-500/15 text-amber-300 ring-amber-500/30',
  paused: 'bg-zinc-700/50 text-zinc-300 ring-zinc-600',
}

const dayKey = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const localIso = (d: Date) => `${dayKey(d)}T00:00`
const time = (ts: string) => new Date(ts.endsWith('Z') || ts.includes('+') ? ts : ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

export default function Calendar() {
  const [month, setMonth] = useState(() => { const d = new Date(); return new Date(d.getFullYear(), d.getMonth(), 1) })
  const [selected, setSelected] = useState<Selected | null>(null)

  // Six weeks starting on the Monday on or before the 1st.
  const gridStart = useMemo(() => { const d = new Date(month); d.setDate(1 - ((d.getDay() + 6) % 7)); return d }, [month])
  const gridEnd = useMemo(() => { const d = new Date(gridStart); d.setDate(d.getDate() + 42); return d }, [gridStart])
  const { data } = useQuery({
    queryKey: ['automations', 'calendar', localIso(gridStart)],
    queryFn: () => api<Data>(`/calendar?start=${localIso(gridStart)}&end=${localIso(gridEnd)}`),
  })

  const byDay = useMemo(() => {
    const out: Record<string, { planned: Record<number, string[]>; ran: Ran[] }> = {}
    const slot = (k: string) => (out[k] ??= { planned: {}, ran: [] })
    for (const p of data?.planned ?? []) (slot(dayKey(new Date(p.at))).planned[p.automation_id] ??= []).push(p.at)
    for (const r of data?.ran ?? []) slot(dayKey(new Date(r.started_at))).ran.push(r)
    return out
  }, [data])

  const autos = Object.fromEntries((data?.automations ?? []).map((a) => [a.id, a]))
  const types = Object.fromEntries((data?.job_types ?? []).map((t) => [t.id, t]))
  const today = dayKey(new Date())
  const days = Array.from({ length: 42 }, (_, i) => { const d = new Date(gridStart); d.setDate(d.getDate() + i); return d })
  const shift = (n: number) => setMonth(new Date(month.getFullYear(), month.getMonth() + n, 1))

  return (
    <div className="flex">
      <div className="min-w-0 flex-1 px-8 py-6">
        <div className="flex items-center justify-between">
          <div>
            <h1 className="text-2xl font-semibold">Calendar</h1>
            <p className="text-sm text-zinc-500">Planned automations and jobs that have run. Click one for details.</p>
          </div>
          <div className="flex items-center gap-2">
            <button onClick={() => setMonth(new Date(new Date().getFullYear(), new Date().getMonth(), 1))}
              className="rounded-lg border border-zinc-800 bg-zinc-900 px-3 py-1.5 text-sm text-zinc-300 hover:border-zinc-600">Today</button>
            <button onClick={() => shift(-1)} className="rounded-lg border border-zinc-800 bg-zinc-900 p-1.5 hover:border-zinc-600"><ChevronLeft size={18} /></button>
            <div className="w-40 text-center font-medium">{month.toLocaleDateString([], { month: 'long', year: 'numeric' })}</div>
            <button onClick={() => shift(1)} className="rounded-lg border border-zinc-800 bg-zinc-900 p-1.5 hover:border-zinc-600"><ChevronRight size={18} /></button>
          </div>
        </div>

        <div className="mt-5 grid grid-cols-7 overflow-hidden rounded-xl border border-zinc-800">
          {WEEKDAYS.map((d) => <div key={d} className="border-b border-zinc-800 bg-zinc-900 px-2 py-1.5 text-xs font-medium uppercase tracking-wide text-zinc-500">{d}</div>)}
          {days.map((d, i) => {
            const k = dayKey(d)
            const slot = byDay[k]
            const outside = d.getMonth() !== month.getMonth()
            const planned = Object.entries(slot?.planned ?? {})
            return (
              <div key={k} className={clsx('min-h-28 border-zinc-800 p-1.5', i % 7 !== 6 && 'border-r', i < 35 && 'border-b', outside && 'bg-zinc-950/60')}>
                <div className={clsx('mb-1 flex h-6 w-6 items-center justify-center rounded-full text-xs',
                  k === today ? 'bg-amber-500 font-semibold text-zinc-950' : outside ? 'text-zinc-600' : 'text-zinc-400')}>{d.getDate()}</div>
                <div className="space-y-1">
                  {slot?.ran.map((r) => (
                    <button key={`r${r.id}`} onClick={() => setSelected({ type: 'job', job: r })}
                      className={clsx('block w-full truncate rounded px-1.5 py-0.5 text-left text-[11px] ring-1 ring-inset', statusTone[r.status] ?? statusTone.cancelled)}>
                      {time(r.started_at)} {r.title}
                    </button>
                  ))}
                  {planned.map(([aid, times]) => {
                    const a = autos[Number(aid)]
                    if (!a) return null
                    return (
                      <button key={`p${aid}`} onClick={() => setSelected({ type: 'automation', id: a.id })}
                        className="block w-full truncate rounded border border-dashed border-zinc-700 px-1.5 py-0.5 text-left text-[11px] text-zinc-300 hover:border-amber-500/60">
                        {times.length > 1 ? `${a.name} ×${times.length}` : `${time(times[0])} ${a.name}`}
                      </button>
                    )
                  })}
                </div>
              </div>
            )
          })}
        </div>
        <div className="mt-3 flex flex-wrap gap-4 text-xs text-zinc-500">
          <span className="flex items-center gap-1.5"><span className="h-3 w-5 rounded border border-dashed border-zinc-600" />Planned</span>
          <span className="flex items-center gap-1.5"><span className={clsx('h-3 w-5 rounded ring-1 ring-inset', statusTone.done)} />Done</span>
          <span className="flex items-center gap-1.5"><span className={clsx('h-3 w-5 rounded ring-1 ring-inset', statusTone.failed)} />Failed</span>
          <span className="flex items-center gap-1.5"><span className={clsx('h-3 w-5 rounded ring-1 ring-inset', statusTone.cancelled)} />Stopped</span>
        </div>
      </div>

      {selected && (
        <aside className="sticky top-0 h-screen w-96 shrink-0 overflow-y-auto border-l border-zinc-800 bg-zinc-900/80 p-5">
          <button onClick={() => setSelected(null)} className="float-right text-zinc-400 hover:text-zinc-100"><X size={18} /></button>
          {selected.type === 'automation' && autos[selected.id] &&
            <AutomationDetails a={autos[selected.id]} type={types[autos[selected.id].job_type]} ran={(data?.ran ?? []).filter((r) => r.automation_id === selected.id)}
              onJob={(job) => setSelected({ type: 'job', job })} />}
          {selected.type === 'job' &&
            <JobDetails job={selected.job} automation={selected.job.automation_id ? autos[selected.job.automation_id] : undefined}
              onAutomation={(id) => setSelected({ type: 'automation', id })} />}
        </aside>
      )}
    </div>
  )
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="py-2"><div className="text-xs text-zinc-500">{label}</div><div className="text-sm text-zinc-200">{children}</div></div>
}

function AutomationDetails({ a, type, ran, onJob }: { a: Automation; type?: JobType; ran: Ran[]; onJob: (r: Ran) => void }) {
  const navigate = useNavigate()
  const run = useMutation({ mutationFn: () => api(`/automations/${a.id}/run`, { method: 'POST' }) })
  const toggle = useMutation({ mutationFn: () => api(`/automations/${a.id}`, { method: 'PUT', json: { enabled: !a.enabled } }) })
  return (
    <div>
      <div className="text-xs font-medium uppercase tracking-wide text-amber-400">Automation</div>
      <h2 className="mt-1 text-lg font-semibold">{a.name}</h2>
      <p className="mt-1 text-sm text-zinc-400">{type?.description}</p>
      {type?.touches_disks && <p className="mt-2 flex items-center gap-1.5 text-xs text-zinc-500"><HardDrive size={13} />Reads or writes files on disk</p>}
      <div className="mt-4 divide-y divide-zinc-800">
        <Field label="Job">{type?.label ?? a.job_type}</Field>
        <Field label="Schedule">{describeSchedule(a.schedule)}</Field>
        <Field label="Status">
          <button onClick={() => toggle.mutate()} className={clsx('rounded px-2 py-0.5 text-xs font-medium', a.enabled ? 'bg-emerald-500/15 text-emerald-300' : 'bg-zinc-800 text-zinc-400')}>
            {a.enabled ? 'On' : 'Off'} – click to turn {a.enabled ? 'off' : 'on'}
          </button>
        </Field>
        <Field label="Next run">{a.enabled && a.next_run ? new Date(a.next_run).toLocaleString() : '–'}</Field>
        <Field label="Last run">{a.last_run ? new Date(a.last_run).toLocaleString() : 'Never'}</Field>
      </div>
      <div className="mt-4 flex gap-2">
        <button onClick={() => navigate(`/automations?edit=${a.id}`)} className="inline-flex items-center gap-1.5 rounded-lg bg-amber-500 px-3 py-1.5 text-sm font-medium text-zinc-950 hover:bg-amber-400">
          <Pencil size={14} />Edit
        </button>
        <button onClick={() => run.mutate()} disabled={run.isPending} className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 px-3 py-1.5 text-sm hover:border-zinc-500">
          <Play size={14} />{run.isSuccess ? 'Started' : 'Run now'}
        </button>
      </div>
      {ran.length > 0 && (
        <div className="mt-6">
          <div className="mb-2 text-xs font-medium uppercase tracking-wide text-zinc-500">Runs this month</div>
          <div className="space-y-1">
            {ran.slice().reverse().map((r) => (
              <button key={r.id} onClick={() => onJob(r)} className={clsx('block w-full truncate rounded px-2 py-1 text-left text-xs ring-1 ring-inset', statusTone[r.status] ?? statusTone.cancelled)}>
                {new Date(r.started_at).toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })} · {r.status}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

function JobDetails({ job, automation, onAutomation }: { job: Ran; automation?: Automation; onAutomation: (id: number) => void }) {
  const secs = job.finished_at ? Math.round((new Date(job.finished_at).getTime() - new Date(job.started_at).getTime()) / 1000) : null
  return (
    <div>
      <div className="text-xs font-medium uppercase tracking-wide text-amber-400">{automation ? 'Automatic run' : 'Manual run'}</div>
      <h2 className="mt-1 text-lg font-semibold">{job.title}</h2>
      <span className={clsx('mt-2 inline-block rounded px-2 py-0.5 text-xs font-medium ring-1 ring-inset', statusTone[job.status] ?? statusTone.cancelled)}>{job.status}</span>
      <div className="mt-3 divide-y divide-zinc-800">
        <Field label="Started">{new Date(job.started_at).toLocaleString()}</Field>
        <Field label="Finished">{job.finished_at ? new Date(job.finished_at).toLocaleString() : '–'}</Field>
        <Field label="Duration">{secs === null ? '–' : secs < 90 ? `${secs} s` : `${Math.round(secs / 60)} min`}</Field>
        {job.total ? <Field label="Progress">{job.done} of {job.total}</Field> : null}
        <Field label="Result">{job.message ?? '–'}</Field>
      </div>
      <div className="mt-4 flex flex-wrap gap-2">
        <Link to={`/activity?job=${job.id}`} className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 px-3 py-1.5 text-sm hover:border-zinc-500">
          <ScrollText size={14} />Show log
        </Link>
        {automation && (
          <button onClick={() => onAutomation(automation.id)} className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 px-3 py-1.5 text-sm hover:border-zinc-500">
            Automation settings
          </button>
        )}
        {job.item_id && <Link to={`/item/${job.item_id}`} className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 px-3 py-1.5 text-sm hover:border-zinc-500">Open title</Link>}
      </div>
    </div>
  )
}
