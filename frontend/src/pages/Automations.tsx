import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { HardDrive, Play, Plus, Trash2 } from 'lucide-react'
import clsx from 'clsx'
import { api, timeAgo } from '../lib/api'

type Schedule = { type: 'interval'; hours: number } | { type: 'daily'; time: string } | { type: 'weekly'; time: string; days: number[] }
type Automation = { id: number; name: string; job_type: string; schedule: Schedule; enabled: number; last_run?: string; next_run?: string }
type JobType = { id: string; label: string; description: string; touches_disks: boolean }

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
const input = 'rounded-lg border border-zinc-700 bg-zinc-950 px-2 py-1.5 text-sm outline-none focus:border-amber-500/60'

function describe(s: Schedule) {
  if (s.type === 'interval') return `Every ${s.hours} h`
  if (s.type === 'daily') return `Daily at ${s.time}`
  return `${s.days.map((d) => DAYS[d]).join(', ')} at ${s.time}`
}

function when(ts?: string) {
  if (!ts) return '–'
  const d = new Date(ts)
  return d.toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' })
}

export default function Automations() {
  const { data } = useQuery({ queryKey: ['automations'], queryFn: () => api<{ automations: Automation[]; job_types: JobType[] }>('/automations') })
  const [adding, setAdding] = useState(false)
  const types = Object.fromEntries((data?.job_types ?? []).map((t) => [t.id, t]))

  return (
    <div className="max-w-5xl px-8 py-6">
      <div className="flex items-end justify-between">
        <div>
          <h1 className="text-2xl font-semibold">Automations</h1>
          <p className="text-sm text-zinc-500">Jobs that run on their own. Running jobs can be paused or stopped from the sidebar.</p>
        </div>
        {!adding && <button onClick={() => setAdding(true)} className="inline-flex items-center gap-1 rounded-lg bg-amber-500 px-3 py-2 text-sm font-medium text-zinc-950 hover:bg-amber-400"><Plus size={15} />New</button>}
      </div>

      {adding && data && <Editor types={data.job_types} onDone={() => setAdding(false)} />}

      <div className="mt-6 space-y-3">
        {data?.automations.map((a) => <Row key={a.id} a={a} type={types[a.job_type]} types={data.job_types} />)}
      </div>
    </div>
  )
}

function Row({ a, type, types }: { a: Automation; type?: JobType; types: JobType[] }) {
  const [editing, setEditing] = useState(false)
  const toggle = useMutation({ mutationFn: () => api(`/automations/${a.id}`, { method: 'PUT', json: { enabled: !a.enabled } }) })
  const run = useMutation({ mutationFn: () => api(`/automations/${a.id}/run`, { method: 'POST' }) })
  const remove = useMutation({ mutationFn: () => api(`/automations/${a.id}`, { method: 'DELETE' }) })
  if (editing) return <Editor types={types} existing={a} onDone={() => setEditing(false)} />
  return (
    <div className={clsx('flex items-center gap-4 rounded-xl border border-zinc-800 bg-zinc-900/50 p-4', !a.enabled && 'opacity-60')}>
      <button onClick={() => toggle.mutate()} title={a.enabled ? 'On' : 'Off'}
        className={clsx('relative h-5 w-9 shrink-0 rounded-full transition', a.enabled ? 'bg-amber-500' : 'bg-zinc-700')}>
        <span className={clsx('absolute top-0.5 h-4 w-4 rounded-full bg-white transition', a.enabled ? 'left-4.5' : 'left-0.5')} />
      </button>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2 font-medium">
          {a.name}
          {type?.touches_disks && <span title="Reads or writes files on disk" className="text-zinc-500"><HardDrive size={14} /></span>}
        </div>
        <div className="text-xs text-zinc-500">{type?.description}</div>
      </div>
      <div className="w-44 text-right text-xs">
        <div className="text-zinc-300">{describe(a.schedule)}</div>
        <div className="text-zinc-500">{a.enabled ? `Next: ${when(a.next_run)}` : 'Off'}{a.last_run && ` · last ${timeAgo(a.last_run)}`}</div>
      </div>
      <div className="flex items-center gap-1">
        <button onClick={() => run.mutate()} title="Run now" className="rounded p-1.5 text-zinc-400 hover:bg-zinc-800 hover:text-emerald-400"><Play size={15} /></button>
        <button onClick={() => setEditing(true)} className="rounded px-2 py-1 text-xs text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100">Edit</button>
        <button onClick={() => confirm(`Delete “${a.name}”?`) && remove.mutate()} title="Delete" className="rounded p-1.5 text-zinc-500 hover:bg-zinc-800 hover:text-red-400"><Trash2 size={15} /></button>
      </div>
    </div>
  )
}

function Editor({ types, existing, onDone }: { types: JobType[]; existing?: Automation; onDone: () => void }) {
  const [jobType, setJobType] = useState(existing?.job_type ?? types[0]?.id)
  const [name, setName] = useState(existing?.name ?? '')
  const [schedule, setSchedule] = useState<Schedule>(existing?.schedule ?? { type: 'daily', time: '03:00' })
  const save = useMutation({
    mutationFn: () => existing
      ? api(`/automations/${existing.id}`, { method: 'PUT', json: { name, schedule } })
      : api('/automations', { method: 'POST', json: { name, job_type: jobType, schedule } }),
    onSuccess: onDone,
  })
  const setType = (t: Schedule['type']) => setSchedule(t === 'interval' ? { type: 'interval', hours: 6 }
    : t === 'daily' ? { type: 'daily', time: 'time' in schedule ? schedule.time : '03:00' }
    : { type: 'weekly', time: 'time' in schedule ? schedule.time : '03:00', days: [6] })

  return (
    <div className="mt-4 space-y-4 rounded-xl border border-amber-500/30 bg-zinc-900/70 p-4">
      <div className="grid gap-3 md:grid-cols-2">
        <label className="text-sm">
          <span className="text-zinc-400">Job</span>
          <select disabled={!!existing} value={jobType} onChange={(e) => setJobType(e.target.value)} className={clsx(input, 'mt-1 w-full')}>
            {types.map((t) => <option key={t.id} value={t.id}>{t.label}</option>)}
          </select>
          <span className="mt-1 block text-xs text-zinc-500">{types.find((t) => t.id === jobType)?.description}</span>
        </label>
        <label className="text-sm">
          <span className="text-zinc-400">Name</span>
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder={types.find((t) => t.id === jobType)?.label} className={clsx(input, 'mt-1 w-full')} />
        </label>
      </div>
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <div className="flex gap-1 rounded-lg border border-zinc-800 bg-zinc-950 p-1">
          {(['interval', 'daily', 'weekly'] as const).map((t) => (
            <button key={t} onClick={() => setType(t)} className={clsx('rounded-md px-3 py-1 capitalize', schedule.type === t ? 'bg-zinc-700 text-zinc-100' : 'text-zinc-400')}>
              {t === 'interval' ? 'Every N hours' : t}</button>
          ))}
        </div>
        {schedule.type === 'interval' && (
          <label className="flex items-center gap-2">every <input type="number" min={0.25} step={0.25} value={schedule.hours}
            onChange={(e) => setSchedule({ type: 'interval', hours: Number(e.target.value) })} className={clsx(input, 'w-20')} /> hours</label>
        )}
        {schedule.type === 'weekly' && (
          <div className="flex gap-1">
            {DAYS.map((d, i) => (
              <button key={d} onClick={() => setSchedule({ ...schedule, days: schedule.days.includes(i) ? schedule.days.filter((x) => x !== i) : [...schedule.days, i] })}
                className={clsx('rounded-md px-2 py-1 text-xs', schedule.days.includes(i) ? 'bg-amber-500/20 text-amber-300' : 'bg-zinc-800 text-zinc-400')}>{d}</button>
            ))}
          </div>
        )}
        {schedule.type !== 'interval' && (
          <label className="flex items-center gap-2">at <input type="time" value={schedule.time}
            onChange={(e) => setSchedule({ ...schedule, time: e.target.value } as Schedule)} className={input} /></label>
        )}
      </div>
      <div className="flex gap-2">
        <button onClick={() => save.mutate()} className="rounded-lg bg-amber-500 px-3 py-1.5 text-sm font-medium text-zinc-950 hover:bg-amber-400">Save</button>
        <button onClick={onDone} className="rounded-lg px-3 py-1.5 text-sm text-zinc-400 hover:text-zinc-100">Cancel</button>
        {save.isError && <span className="self-center text-sm text-red-300">{(save.error as Error).message}</span>}
      </div>
    </div>
  )
}
