import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Moon, Play, RotateCcw, Sun } from 'lucide-react'
import clsx from 'clsx'
import { api, imageUrl } from '../lib/api'

type Cfg = { enabled: boolean; window_start: string; window_end: string; batch: number; bazarr_search: boolean; replace_damaged: boolean }
type Overview = {
  total: number; seen: number; curated: number; in_window: boolean; settings: Cfg
  counts: Record<string, Record<'done' | 'waiting' | 'needs_you' | 'later' | 'failed', number>>
  needs_you: { id: number; poster_id: number; name: string; stage: string; status: string; note: string | null; at: string }[]
  automation: { enabled: boolean; replaced_still_on: string[] }
}

const STAGES: [string, string, string][] = [
  ['identify', 'Identify', 'Linked to Radarr/Sonarr; wrong Plex matches fixed by id'],
  ['inspect', 'Inspect', 'File read, HDR details, damage'],
  ['subtitles', 'Subtitles', 'Swedish and English: Bazarr, Clean & sync'],
  ['tracks', 'Tracks', 'Muxarr, leftover files, replaced embedded tracks'],
  ['picture', 'Picture', 'Colour info, unknown audio languages'],
  ['verify', 'Verify', 'Read again, Plex told'],
]

export default function Curate() {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['curate'], queryFn: () => api<Overview>('/curate'), refetchInterval: 10000 })
  const done = () => qc.invalidateQueries({ queryKey: ['curate'] })
  const save = useMutation({ mutationFn: (cfg: Cfg) => api('/settings', { method: 'PUT', json: { curate: cfg } }), onSuccess: done })
  const takeover = useMutation({ mutationFn: (undo: boolean) => api('/curate/takeover', { method: 'POST', json: { undo } }), onSuccess: done })
  const run = useMutation({ mutationFn: () => api('/curate/run', { method: 'POST' }) })
  const retry = useMutation({ mutationFn: (id: number) => api(`/curate/items/${id}/retry`, { method: 'POST' }), onSuccess: done })
  const [filter, setFilter] = useState<string | null>(null)
  const d = q.data
  if (!d) return <div className="px-8 py-6 text-zinc-500">Reading…</div>
  const c = d.settings
  const set = (patch: Partial<Cfg>) => save.mutate({ ...c, ...patch })
  const needs = d.needs_you.filter((n) => !filter || n.stage === filter)

  return (
    <div className="px-8 py-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Curate</h1>
          <p className="max-w-3xl text-sm text-zinc-500">
            Every movie and episode goes through the same stages. Stages that rewrite a file run only in the night window, one at a time at the
            lowest priority, and never on a file still shared with a torrent. What a stage can't decide lands here under Needs you.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <span className={clsx('inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs', d.in_window ? 'bg-indigo-500/15 text-indigo-200' : 'bg-zinc-800 text-zinc-400')}>
            {d.in_window ? <Moon size={13} /> : <Sun size={13} />}{d.in_window ? 'In the night window' : 'Outside the night window: light stages only'}
          </span>
          <button onClick={() => run.mutate()} disabled={run.isPending} className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 px-3 py-1.5 text-sm hover:border-amber-500/60">
            <Play size={14} />{run.isSuccess ? 'Started' : 'Run now'}
          </button>
        </div>
      </div>

      {(!d.automation.enabled || d.automation.replaced_still_on.length > 0) ? (
        <div className="mt-4 flex flex-wrap items-center gap-3 rounded-xl border border-amber-500/30 bg-amber-500/5 px-4 py-3 text-sm">
          <span className="text-zinc-300">
            {d.automation.enabled ? 'Curate is on, but these still run on their own: ' : 'Curate is off. Turning it on switches off the separate automations it does the work of: '}
            <span className="text-zinc-400">{d.automation.replaced_still_on.join(', ') || 'none'}</span>
          </span>
          <button onClick={() => takeover.mutate(false)} className="ml-auto rounded-lg bg-amber-500 px-3 py-1.5 font-medium text-zinc-950 hover:bg-amber-400">Let Curate take over</button>
        </div>
      ) : (
        <div className="mt-4 flex items-center gap-3 text-sm text-emerald-300">
          Curate runs every hour and has taken over the separate automations.
          <button onClick={() => takeover.mutate(true)} className="text-xs text-zinc-500 hover:text-zinc-300">Turn the separate automations back on</button>
        </div>
      )}

      <div className="mt-4 flex flex-wrap items-center gap-x-6 gap-y-2 rounded-xl border border-zinc-800 bg-zinc-900/50 px-4 py-3 text-sm text-zinc-400">
        <label className="flex items-center gap-2">Night window
          <input type="time" defaultValue={c.window_start} key={'s' + c.window_start} onBlur={(e) => e.target.value !== c.window_start && set({ window_start: e.target.value })}
            className="rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1 text-zinc-100" />
          to
          <input type="time" defaultValue={c.window_end} key={'e' + c.window_end} onBlur={(e) => e.target.value !== c.window_end && set({ window_end: e.target.value })}
            className="rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1 text-zinc-100" />
        </label>
        <label className="flex items-center gap-2">Titles per run
          <input type="number" min={1} max={2000} defaultValue={c.batch} key={'b' + c.batch} onBlur={(e) => Number(e.target.value) !== c.batch && set({ batch: Number(e.target.value) })}
            className="w-20 rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1 text-right text-zinc-100" />
        </label>
        <label className="flex items-center gap-2" title="A missing Swedish or English subtitle is searched in Bazarr, at most once a week per title">
          <input type="checkbox" checked={c.bazarr_search} onChange={(e) => set({ bazarr_search: e.target.checked })} className="accent-amber-500" />Search Bazarr for missing subtitles
        </label>
        <label className="flex items-center gap-2" title="A file Muxarr found damaged is replaced through Radarr/Sonarr: deleted only when a replacement is there, subtitles kept">
          <input type="checkbox" checked={c.replace_damaged} onChange={(e) => set({ replace_damaged: e.target.checked })} className="accent-amber-500" />Replace damaged files on its own
        </label>
      </div>

      <div className="mt-5 flex flex-wrap items-baseline gap-4 text-sm">
        <span className="text-2xl font-semibold text-emerald-300">{d.curated}</span><span className="text-zinc-400">of {d.total} titles curated</span>
        <span className="text-zinc-500">· {d.seen} looked at so far</span>
      </div>
      <div className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        {STAGES.map(([k, label, hint], i) => {
          const n = d.counts[k]
          return (
            <button key={k} onClick={() => setFilter(filter === k ? null : k)} title={hint}
              className={clsx('rounded-xl border p-3 text-left', filter === k ? 'border-amber-500/60 bg-amber-500/10' : 'border-zinc-800 bg-zinc-900/50 hover:border-zinc-600')}>
              <div className="text-xs text-zinc-500">{i + 1} · {label}</div>
              <div className="mt-1 text-xl font-semibold text-emerald-300">{n.done}</div>
              <div className="mt-1 space-y-0.5 text-[11px]">
                {n.needs_you + n.failed > 0 && <div className="text-amber-300">{n.needs_you + n.failed} need you</div>}
                {n.waiting > 0 && <div className="text-sky-300">{n.waiting} waiting</div>}
                {n.later > 0 && <div className="text-indigo-300">{n.later} for the night</div>}
              </div>
            </button>
          )
        })}
      </div>

      <section className="mt-6">
        <h2 className="text-lg font-semibold">Needs you {needs.length > 0 && <span className="text-sm font-normal text-zinc-500">{needs.length}{filter ? ` in ${filter}` : ''}</span>}</h2>
        {needs.length === 0 ? <p className="mt-2 text-sm text-zinc-500">Nothing waits for you.</p> : (
          <div className="mt-2 divide-y divide-zinc-800/70">
            {needs.map((n) => (
              <div key={n.id} className="flex items-center gap-3 py-2.5">
                <img src={imageUrl(n.poster_id, 80)} alt="" loading="lazy" className="h-12 w-8 rounded bg-zinc-800 object-cover" />
                <div className="min-w-0 flex-1">
                  <Link to={`/item/${n.id}`} className="text-sm font-medium hover:text-amber-400">{n.name}</Link>
                  <div className="text-xs text-zinc-400">
                    <span className={clsx('mr-2 rounded px-1.5 py-0.5', n.status === 'failed' ? 'bg-red-500/15 text-red-300' : 'bg-amber-500/15 text-amber-200')}>
                      {STAGES.find((s) => s[0] === n.stage)?.[1]}</span>{n.note}
                  </div>
                </div>
                <button onClick={() => retry.mutate(n.id)} title="Run this title again from the stage that stopped (after you've sorted it out)"
                  className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-zinc-700 px-2.5 py-1 text-xs hover:border-amber-500/60"><RotateCcw size={12} />Try again</button>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  )
}
