import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Moon, Play, Settings2, Sun } from 'lucide-react'
import clsx from 'clsx'
import { api } from '../lib/api'

type Cfg = { enabled: boolean; window_start: string; window_end: string; batch: number; bazarr_search: boolean; replace_damaged: boolean; better_search: boolean; better_per_night: number }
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

export function CuratePanel() {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['curate'], queryFn: () => api<Overview>('/curate'), refetchInterval: 15000 })
  const done = () => qc.invalidateQueries({ queryKey: ['curate'] })
  const save = useMutation({ mutationFn: (cfg: Cfg) => api('/settings', { method: 'PUT', json: { curate: cfg } }), onSuccess: done })
  const takeover = useMutation({ mutationFn: (undo: boolean) => api('/curate/takeover', { method: 'POST', json: { undo } }), onSuccess: done })
  const run = useMutation({ mutationFn: () => api('/curate/run', { method: 'POST' }) })
  const [open, setOpen] = useState(false)
  const d = q.data
  if (!d) return null
  const c = d.settings
  const set = (patch: Partial<Cfg>) => save.mutate({ ...c, ...patch })
  const busy = STAGES.reduce((a, [k]) => a + d.counts[k].waiting + d.counts[k].later, 0)

  return (
    <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
        <span><span className="text-lg font-semibold text-emerald-300">{d.curated}</span><span className="text-zinc-400"> of {d.total} curated</span></span>
        {busy > 0 && <span className="text-zinc-500" title="Waiting on a torrent, Muxarr or the night window">{busy} on the way</span>}
        <div className="hidden flex-1 gap-1 md:flex" title="Titles through each stage: Identify · Inspect · Subtitles · Tracks · Picture · Verify">
          {STAGES.map(([k, label, hint]) => {
            const n = d.counts[k]; const all = Math.max(d.total, 1)
            return (
              <div key={k} className="flex-1" title={`${label}: ${hint}. ${n.done} done, ${n.waiting} waiting, ${n.later} for the night, ${n.needs_you + n.failed} need you`}>
                <div className="h-1.5 overflow-hidden rounded-full bg-zinc-800"><div className="h-full bg-emerald-500/70" style={{ width: `${(100 * n.done) / all}%` }} /></div>
                <div className="mt-0.5 text-[10px] text-zinc-500">{label}</div>
              </div>
            )
          })}
        </div>
        <span className={clsx('inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs', d.in_window ? 'bg-indigo-500/15 text-indigo-200' : 'bg-zinc-800 text-zinc-400')}
          title={`Files are rewritten only between ${c.window_start} and ${c.window_end}`}>
          {d.in_window ? <Moon size={13} /> : <Sun size={13} />}{d.in_window ? 'Night window' : `Night ${c.window_start}–${c.window_end}`}
        </span>
        <button onClick={() => run.mutate()} disabled={run.isPending} title="Run Curate now (light stages only outside the night window)"
          className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 px-2.5 py-1 text-xs hover:border-amber-500/60"><Play size={13} />{run.isSuccess ? 'Started' : 'Run'}</button>
        <button onClick={() => setOpen(!open)} title="Curate settings" className={clsx('rounded-lg border px-2 py-1', open ? 'border-amber-500/60 text-amber-300' : 'border-zinc-700 text-zinc-400 hover:text-zinc-200')}><Settings2 size={14} /></button>
      </div>

      {(!d.automation.enabled || d.automation.replaced_still_on.length > 0) && (
        <div className="mt-3 flex flex-wrap items-center gap-3 rounded-lg border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-sm">
          <span className="text-zinc-300">{d.automation.enabled ? 'Still running on their own: ' : 'Curate is off. Turning it on switches off: '}
            <span className="text-zinc-400">{d.automation.replaced_still_on.join(', ') || 'nothing'}</span></span>
          <button onClick={() => takeover.mutate(false)} className="ml-auto rounded-lg bg-amber-500 px-3 py-1 font-medium text-zinc-950 hover:bg-amber-400">Let Curate take over</button>
        </div>
      )}

      {open && (
        <div className="mt-3 flex flex-wrap items-center gap-x-6 gap-y-2 border-t border-zinc-800 pt-3 text-sm text-zinc-400">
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
          <label className="flex items-center gap-2" title="Titles with a poor file (old codec, SD, very low bitrate) are searched in Radarr/Sonarr at night, each at most every two weeks. A clearly better release becomes a proposal under Fixes; nothing is grabbed on its own.">
            <input type="checkbox" checked={c.better_search} onChange={(e) => set({ better_search: e.target.checked })} className="accent-amber-500" />Look for better releases, at most
            <input type="number" min={0} max={200} defaultValue={c.better_per_night} key={'n' + c.better_per_night}
              onBlur={(e) => Number(e.target.value) !== c.better_per_night && set({ better_per_night: Number(e.target.value) })}
              className="w-16 rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1 text-right text-zinc-100" />a night
          </label>
          <ShrinkSettings />
          {d.automation.enabled && d.automation.replaced_still_on.length === 0 && (
            <button onClick={() => takeover.mutate(true)} className="text-xs text-zinc-500 hover:text-zinc-300">Turn the separate automations back on</button>
          )}
        </div>
      )}
    </div>
  )
}

type ShrinkCfg = { enabled: boolean; auto: boolean; encoder: string; vmaf: number; preset: number; min_saving_pct: number; keep_days: number
  include_locked: boolean; smaller_releases: boolean; tests_per_night: number }

function ShrinkSettings() {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['shrink'], queryFn: () => api<{ settings: ShrinkCfg; vmaf: boolean; ready: boolean; why_not?: string | null; saved: number; counts: Record<string, number> }>('/shrink') })
  const save = useMutation({ mutationFn: (v: Partial<ShrinkCfg>) => api('/settings', { method: 'PUT', json: { shrink: v } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['shrink'] }) })
  const gpu = useMutation({ mutationFn: () => api<{ ok: boolean; message: string }>('/shrink/gpu-check', { method: 'POST' }) })
  if (!q.data) return null
  const c = q.data.settings
  const num = (k: keyof ShrinkCfg, min: number, max: number, w = 'w-14') => (
    <input type="number" min={min} max={max} defaultValue={c[k] as number} key={k + String(c[k])}
      onBlur={(e) => Number(e.target.value) !== c[k] && save.mutate({ [k]: Number(e.target.value) })}
      className={`${w} rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1 text-right text-zinc-100`} />
  )
  return (
    <div className="flex w-full flex-wrap items-center gap-x-6 gap-y-2 border-t border-zinc-800 pt-3">
      <span className="text-zinc-300">Smaller files</span>
      <label className="flex items-center gap-2" title="At night, ab-av1 searches each candidate for the AV1 setting that keeps VMAF on samples from across the film. What keeps its quality and saves enough is proposed under Fixes.">
        <input type="checkbox" checked={c.enabled} onChange={(e) => save.mutate({ enabled: e.target.checked })} className="accent-amber-500" />Look for files to shrink (AV1)
      </label>
      <label className="flex items-center gap-2" title="Shrink without asking when the samples pass. Off: each one waits for “Shrink tonight” under Fixes.">
        <input type="checkbox" checked={c.auto} onChange={(e) => save.mutate({ auto: e.target.checked })} className="accent-amber-500" />Shrink on its own
      </label>
      <label className="flex items-center gap-2" title="Ask Radarr/Sonarr for a release of the same quality at most 60 % of the size, as a proposal under Fixes">
        <input type="checkbox" checked={c.smaller_releases} onChange={(e) => save.mutate({ smaller_releases: e.target.checked })} className="accent-amber-500" />Look for smaller releases
      </label>
      <label className="flex items-center gap-2" title="Only the picture is re-encoded; audio, subtitles and chapters are copied untouched. Off: titles locked as final are never touched.">
        <input type="checkbox" checked={c.include_locked} onChange={(e) => save.mutate({ include_locked: e.target.checked })} className="accent-amber-500" />Also titles locked as final
      </label>
      <label className="flex items-center gap-2" title="The GPU is much faster; its files are usually somewhat bigger at the same VMAF. A title tested with one encoder must be tested again after switching.">Encoder
        <select value={c.encoder} onChange={(e) => save.mutate({ encoder: e.target.value })}
          className="rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1 text-zinc-100">
          <option value="libsvtav1">CPU (SVT-AV1)</option>
          <option value="av1_qsv">Intel GPU (Quick Sync)</option>
        </select>
      </label>
      {c.encoder === 'av1_qsv' && (
        <span className="flex items-center gap-2">
          <button onClick={() => gpu.mutate()} disabled={gpu.isPending} className="rounded-lg border border-zinc-700 px-2.5 py-1 text-xs hover:border-amber-500/60">
            {gpu.isPending ? 'Checking…' : 'Check GPU'}</button>
          {gpu.data && <span className={gpu.data.ok ? 'text-xs text-emerald-300' : 'text-xs text-red-300'}>{gpu.data.message}</span>}
        </span>
      )}
      <label className="flex items-center gap-2" title="ab-av1 picks the highest CRF whose samples still reach this VMAF (95 is ab-av1's default)">Minimum VMAF {num('vmaf', 90, 99)}</label>
      <label className="flex items-center gap-2">At least {num('min_saving_pct', 5, 80)} % smaller</label>
      <label className="flex items-center gap-2">Test {num('tests_per_night', 0, 200)} a night</label>
      <label className="flex items-center gap-2" title="The original stays beside the new file this long, for Undo">Keep originals {num('keep_days', 0, 60)} days</label>
      <span className={q.data.ready ? 'text-xs text-zinc-500' : 'text-xs text-amber-300'}>
        {q.data.ready ? 'ab-av1 with VMAF' : q.data.why_not}{q.data.saved > 0 ? ` · ${(q.data.saved / 1e9).toFixed(1)} GB saved so far` : ''}
      </span>
    </div>
  )
}
