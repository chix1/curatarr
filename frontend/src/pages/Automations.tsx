import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { HardDrive, Play, Plus, Trash2 } from 'lucide-react'
import clsx from 'clsx'
import { api, timeAgo } from '../lib/api'
import { DAYS, describeSchedule, whenShort, type Automation, type JobType, type Schedule } from '../lib/schedule'
import { useSearchParams } from 'react-router-dom'
import { useEffect, useRef } from 'react'

const input = 'rounded-lg border border-zinc-700 bg-zinc-950 px-2 py-1.5 text-sm outline-none focus:border-amber-500/60'
const describe = describeSchedule
const when = whenShort

export default function Automations() {
  const [params] = useSearchParams()
  const editId = Number(params.get('edit')) || null
  const { data } = useQuery({ queryKey: ['automations'], queryFn: () => api<{ automations: Automation[]; job_types: JobType[]; handled_by_curate: string[] }>('/automations') })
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
        {data?.automations.filter((a) => !data.handled_by_curate.includes(a.job_type) || a.enabled)
          .map((a) => <Row key={a.id} a={a} type={types[a.job_type]} types={data.job_types} startEditing={a.id === editId} />)}
      </div>
      {data && data.handled_by_curate.length > 0 && (
        <details className="mt-6 text-sm text-zinc-500">
          <summary className="cursor-pointer hover:text-zinc-300">
            {data.automations.filter((a) => data.handled_by_curate.includes(a.job_type) && !a.enabled).length} switched off, because Curate does their work
          </summary>
          <div className="mt-3 space-y-3 opacity-70">
            {data.automations.filter((a) => data.handled_by_curate.includes(a.job_type) && !a.enabled)
              .map((a) => <Row key={a.id} a={a} type={types[a.job_type]} types={data.job_types} />)}
          </div>
        </details>
      )}
    </div>
  )
}

function Row({ a, type, types, startEditing }: { a: Automation; type?: JobType; types: JobType[]; startEditing?: boolean }) {
  const [editing, setEditing] = useState(!!startEditing)
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => { if (startEditing) ref.current?.scrollIntoView({ block: 'center' }) }, [startEditing])
  const toggle = useMutation({ mutationFn: () => api(`/automations/${a.id}`, { method: 'PUT', json: { enabled: !a.enabled } }) })
  const run = useMutation({ mutationFn: () => api(`/automations/${a.id}/run`, { method: 'POST' }) })
  const remove = useMutation({ mutationFn: () => api(`/automations/${a.id}`, { method: 'DELETE' }) })
  if (editing) return <div ref={ref}><Editor types={types} existing={a} onDone={() => setEditing(false)} /></div>
  return (
    <div ref={ref} className={clsx('flex items-center gap-4 rounded-xl border border-zinc-800 bg-zinc-900/50 p-4', !a.enabled && 'opacity-60')}>
      <button onClick={() => toggle.mutate()} title={a.enabled ? 'On' : 'Off'}
        className={clsx('relative h-5 w-9 shrink-0 rounded-full transition', a.enabled ? 'bg-amber-500' : 'bg-zinc-700')}>
        <span className={clsx('absolute top-0.5 h-4 w-4 rounded-full bg-white transition', a.enabled ? 'left-4.5' : 'left-0.5')} />
      </button>
      <div className="group relative min-w-0 flex-1">
        <div className="flex items-center gap-2 font-medium">
          {a.name}
          {type?.touches_disks && <span title="Reads or writes files on disk" className="text-zinc-500"><HardDrive size={14} /></span>}
        </div>
        <div className="text-xs text-zinc-500">{type?.description}</div>
        {type?.details && (
          <div className="pointer-events-none invisible absolute left-0 top-full z-30 mt-2 w-[32rem] max-w-[80vw] rounded-lg border border-zinc-700 bg-zinc-950 p-3 text-xs leading-relaxed text-zinc-300 opacity-0 shadow-2xl transition group-hover:visible group-hover:opacity-100">
            {type.details.split(' Talks to: ').map((part, i) => i === 0
              ? <p key={i}>{part}</p>
              : <p key={i} className="mt-2 text-zinc-400"><span className="font-semibold text-zinc-200">Talks to:</span> {part}</p>)}
          </div>
        )}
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
