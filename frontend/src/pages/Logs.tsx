import { Fragment, useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Download, Pause, Play, Search } from 'lucide-react'
import clsx from 'clsx'
import { api } from '../lib/api'

type Line = { id: number; ts: string; level: 'debug' | 'info' | 'warning' | 'error'; source: string; job_id: number | null
  job_title: string | null; item_id: number | null; message: string; duration_ms: number | null; detail: any }
type Facets = { sources: { source: string; n: number; errors: number; warnings: number }[]
  jobs: { job_id: number; job_title: string | null; started: string; last: string; n: number; errors: number; warnings: number }[]
  size: number; oldest: string | null; retention_days: number }
type Summary = { slowest: { source: string; message: string; duration_ms: number; ts: string }[]; by_program: { source: string; n: number; ms: number }[] }

const LEVELS = [['all', 'All'], ['warnings', 'Warnings'], ['errors', 'Errors'], ['debug', 'Everything (debug)']] as const

const dur = (ms: number | null) => ms == null ? '' : ms < 1000 ? `${ms} ms` : ms < 120000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.floor(ms / 60000)} min ${Math.round((ms % 60000) / 1000)} s`
const time = (ts: string) => new Date(ts).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' })
const clock = (ts: string) => {
  const d = new Date(ts), today = new Date().toDateString() === d.toDateString()
  return (today ? '' : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) + ' ') + d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
}
const mb = (b: number) => b > 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${(b / 1e6).toFixed(1)} MB`

export default function Logs() {
  const qc = useQueryClient()
  const [params, setParams] = useSearchParams()
  const level = params.get('level') ?? 'all'
  const source = params.get('source')
  const job = params.get('job')
  const [q, setQ] = useState(params.get('q') ?? '')
  const [live, setLive] = useState(true)
  const [open, setOpen] = useState<number | null>(null)
  const set = (patch: Record<string, string | null>) => {
    const n = new URLSearchParams(params)
    for (const [k, v] of Object.entries(patch)) v ? n.set(k, v) : n.delete(k)
    setParams(n, { replace: true })
  }
  useEffect(() => { const t = setTimeout(() => set({ q: q || null }), 400); return () => clearTimeout(t) }, [q])  // eslint-disable-line react-hooks/exhaustive-deps

  const filter = `level=${level}${source ? `&source=${encodeURIComponent(source)}` : ''}${job ? `&job=${job}` : ''}${params.get('q') ? `&q=${encodeURIComponent(params.get('q')!)}` : ''}`
  const facets = useQuery({ queryKey: ['logs-facets'], queryFn: () => api<Facets>('/logs/facets'), refetchInterval: live ? 10000 : false })
  const lines = useInfiniteQuery({
    queryKey: ['logs', filter],
    queryFn: ({ pageParam }) => api<{ lines: Line[] }>(`/logs?${filter}&limit=300${pageParam ? `&before=${pageParam}` : ''}`),
    initialPageParam: 0 as number,
    getNextPageParam: (last) => last.lines.length === 300 ? last.lines[last.lines.length - 1].id : undefined,
    refetchInterval: live ? 3000 : false,
  })
  const rows = useMemo(() => (lines.data?.pages ?? []).flatMap((p) => p.lines), [lines.data])
  const summary = useQuery({ queryKey: ['logs-job', job], enabled: !!job, queryFn: () => api<Summary>(`/logs/job/${job}`), refetchInterval: live ? 5000 : false })
  const retention = useMutation({
    mutationFn: (days: number) => api('/settings', { method: 'PUT', json: { log_retention_days: days } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['logs-facets'] }),
  })
  const f = facets.data
  const jobInfo = f?.jobs.find((j) => String(j.job_id) === job)

  return (
    <div className="px-8 py-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Logs</h1>
          <p className="text-sm text-zinc-500">
            What Curatarr does, which program it asks, in which job, and how long it takes.
            {f && <> Kept {f.retention_days} days · {mb(f.size)}{f.oldest ? ` · from ${time(f.oldest)}` : ''}</>}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex gap-1 rounded-lg border border-zinc-800 bg-zinc-900 p-1">
            {LEVELS.map(([k, l]) => (
              <button key={k} onClick={() => set({ level: k === 'all' ? null : k })} className={clsx('rounded-md px-3 py-1 text-xs font-medium',
                level === k ? 'bg-zinc-700 text-zinc-100' : 'text-zinc-400 hover:text-zinc-200')}>{l}</button>
            ))}
          </div>
          <button onClick={() => setLive(!live)} title={live ? 'Stop following new lines' : 'Follow new lines'}
            className={clsx('inline-flex items-center gap-1 rounded-lg border px-2.5 py-1.5 text-xs', live ? 'border-emerald-500/50 text-emerald-300' : 'border-zinc-700 text-zinc-400')}>
            {live ? <Pause size={13} /> : <Play size={13} />}{live ? 'Live' : 'Paused'}
          </button>
          <a href={`/api/logs/download?${filter.replace(/^level=all&?/, '')}`} className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 px-2.5 py-1.5 text-xs text-zinc-300 hover:border-zinc-500">
            <Download size={13} />Download
          </a>
          <label className="flex items-center gap-1.5 text-xs text-zinc-400" title="Older lines are removed once an hour">
            Keep
            <input type="number" min={1} max={365} defaultValue={f?.retention_days ?? 14} key={f?.retention_days}
              onBlur={(e) => { const v = Number(e.target.value); if (v >= 1 && v !== f?.retention_days) retention.mutate(v) }}
              className="w-14 rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1 text-right text-zinc-100" />
            days
          </label>
        </div>
      </div>

      <div className="mt-4 flex flex-wrap items-center gap-2">
        <div className="relative">
          <Search size={14} className="absolute left-2.5 top-2 text-zinc-500" />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search the log"
            className="w-64 rounded-lg border border-zinc-800 bg-zinc-900 py-1.5 pl-8 pr-3 text-sm outline-none focus:border-zinc-600" />
        </div>
        <select value={job ?? ''} onChange={(e) => set({ job: e.target.value || null })}
          className="max-w-[26rem] rounded-lg border border-zinc-800 bg-zinc-900 px-2 py-1.5 text-sm text-zinc-300">
          <option value="">All jobs</option>
          {f?.jobs.map((j) => <option key={j.job_id} value={j.job_id}>#{j.job_id} {j.job_title ?? ''} · {time(j.started)}{j.errors ? ` · ${j.errors} errors` : ''}</option>)}
        </select>
        <div className="flex flex-wrap gap-1.5">
          {f?.sources.map((s) => {
            const on = source?.split(',').includes(s.source)
            return (
              <button key={s.source} onClick={() => {
                const cur = new Set(source?.split(',') ?? [])
                on ? cur.delete(s.source) : cur.add(s.source)
                set({ source: [...cur].join(',') || null })
              }} className={clsx('rounded-full border px-2.5 py-0.5 text-xs', on ? 'border-amber-500/60 bg-amber-500/10 text-amber-200' : 'border-zinc-700 text-zinc-400 hover:border-zinc-500')}>
                {s.source} <span className="text-zinc-500">{s.n}</span>{s.errors ? <span className="text-red-300"> · {s.errors}</span> : null}
              </button>
            )
          })}
        </div>
      </div>

      {job && (
        <div className="mt-4 rounded-xl border border-zinc-800 bg-zinc-900/50 p-3 text-sm">
          <div className="flex flex-wrap items-center gap-3">
            <span className="font-medium">#{job} {jobInfo?.job_title}</span>
            {jobInfo && <span className="text-xs text-zinc-500">{time(jobInfo.started)} → {time(jobInfo.last)} · {jobInfo.n} lines{jobInfo.errors ? ` · ${jobInfo.errors} errors` : ''}</span>}
            <button onClick={() => set({ job: null })} className="ml-auto text-xs text-zinc-500 hover:text-zinc-200">Show all jobs</button>
          </div>
          {summary.data && (
            <div className="mt-2 grid gap-4 md:grid-cols-2">
              <div>
                <div className="text-xs text-zinc-500">Time per program</div>
                {summary.data.by_program.map((p) => (
                  <div key={p.source} className="flex items-center gap-2 text-xs">
                    <span className="w-28 text-zinc-300">{p.source}</span>
                    <span className="h-1.5 rounded bg-amber-500/70" style={{ width: `${Math.max(2, 100 * p.ms / Math.max(...summary.data!.by_program.map((x) => x.ms)))}px` }} />
                    <span className="text-zinc-400">{dur(p.ms)} · {p.n}×</span>
                  </div>
                ))}
              </div>
              <div>
                <div className="text-xs text-zinc-500">Slowest steps</div>
                {summary.data.slowest.slice(0, 6).map((s, i) => (
                  <div key={i} className="truncate text-xs text-zinc-400"><span className="mr-2 inline-block w-16 text-right text-zinc-200">{dur(s.duration_ms)}</span>{s.source}: {s.message}</div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      <div className="mt-4 overflow-hidden rounded-xl border border-zinc-800">
        <table className="w-full table-fixed text-xs">
          <thead className="bg-zinc-900 text-left text-zinc-500">
            <tr><th className="w-32 px-3 py-2 font-medium">Time</th><th className="w-20 font-medium">Level</th><th className="w-28 font-medium">Program</th>
              <th className="w-56 font-medium">Job</th><th className="font-medium">Message</th><th className="w-20 pr-3 text-right font-medium">Took</th></tr>
          </thead>
          <tbody className="divide-y divide-zinc-800/70 font-mono">
            {rows.map((l) => (
              <Fragment key={l.id}>
                <tr onClick={() => setOpen(open === l.id ? null : l.id)} className={clsx('cursor-pointer align-top hover:bg-zinc-900/60',
                  l.level === 'error' && 'bg-red-500/5', l.level === 'warning' && 'bg-amber-500/5')}>
                  <td className="whitespace-nowrap px-3 py-1.5 text-zinc-500" title={l.ts}>{clock(l.ts)}</td>
                  <td className={clsx('py-1.5', l.level === 'error' ? 'text-red-300' : l.level === 'warning' ? 'text-amber-300' : l.level === 'debug' ? 'text-zinc-600' : 'text-zinc-400')}>{l.level}</td>
                  <td className="py-1.5"><button onClick={(e) => { e.stopPropagation(); set({ source: l.source }) }} className="text-zinc-300 hover:text-amber-300">{l.source}</button></td>
                  <td className="py-1.5 pr-3">{l.job_id ? <button onClick={(e) => { e.stopPropagation(); set({ job: String(l.job_id) }) }} className="block w-full truncate text-left text-zinc-400 hover:text-amber-300" title={l.job_title ?? ''}>#{l.job_id} {l.job_title}</button> : <span className="text-zinc-600">–</span>}</td>
                  <td className={clsx('py-1.5 pr-2 font-sans', l.level === 'debug' ? 'text-zinc-500' : 'text-zinc-200', open === l.id ? 'whitespace-pre-wrap break-words' : 'truncate')}>
                    {l.message}{l.item_id ? <Link to={`/item/${l.item_id}`} onClick={(e) => e.stopPropagation()} className="ml-2 text-amber-400/80 hover:text-amber-300">open</Link> : null}
                  </td>
                  <td className={clsx('py-1.5 pr-3 text-right', (l.duration_ms ?? 0) > 60000 ? 'text-red-300' : (l.duration_ms ?? 0) > 10000 ? 'text-amber-300' : 'text-zinc-500')}>{dur(l.duration_ms)}</td>
                </tr>
                {open === l.id && l.detail && (
                  <tr><td colSpan={6} className="bg-zinc-950 px-3 py-2"><pre className="max-h-96 overflow-auto whitespace-pre-wrap text-[11px] text-zinc-400">{typeof l.detail === 'string' ? l.detail : l.detail.traceback ?? JSON.stringify(l.detail, null, 2)}</pre></td></tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
        {!rows.length && <p className="p-6 text-center text-sm text-zinc-500">{lines.isLoading ? 'Reading…' : 'No lines match.'}</p>}
      </div>
      {lines.hasNextPage && (
        <button onClick={() => lines.fetchNextPage()} disabled={lines.isFetchingNextPage} className="mt-3 text-sm text-zinc-400 hover:text-zinc-200">
          {lines.isFetchingNextPage ? 'Reading…' : 'Older lines'}
        </button>
      )}
    </div>
  )
}
