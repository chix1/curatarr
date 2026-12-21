import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Moon, Play, Settings2, Sun } from 'lucide-react'
import clsx from 'clsx'
import { api } from '../lib/api'

type Cfg = { enabled: boolean; window_start: string; window_end: string; batch: number; bazarr_search: boolean; replace_damaged: boolean; better_search: boolean; better_per_night: number; smaller_search?: boolean; weaker_matches?: boolean; finish?: 'ask' | 'auto' }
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
        <span className="font-medium text-zinc-200">{d.automation.enabled ? 'Curate is on' : 'Curate is off'}</span>
        {busy > 0 && <span className="text-zinc-500" title="Waiting on a torrent, Muxarr or the night window">{busy} on the way</span>}
        <span className="flex-1" />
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
          <label className="flex items-center gap-2" title="What happens when both subtitles are in place and passed every check. A title with any remark always waits for you.">When both subtitles are checked
            <select value={c.finish ?? 'ask'} onChange={(e) => set({ finish: e.target.value as 'ask' | 'auto' })} className="rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1 text-zinc-100">
              <option value="ask">wait for my OK</option>
              <option value="auto">finish on its own</option>
            </select>
          </label>
          <label className="flex items-center gap-2" title="When Bazarr has nothing above its minimum score, up to three weaker matches are downloaded and measured against the film's own subtitle. Only one that lines up with it is kept.">
            <input type="checkbox" checked={c.weaker_matches ?? true} onChange={(e) => set({ weaker_matches: e.target.checked })} className="accent-amber-500" />Try weaker matches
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
          <label className="flex items-center gap-2" title="Large files with an older codec at a high bitrate: Radarr/Sonarr are asked for a release of the same quality at most 60 % of the size, as a proposal under Fixes. Dolby Vision, HDR10+ and HLG files are left alone.">
            <input type="checkbox" checked={!!c.smaller_search} onChange={(e) => set({ smaller_search: e.target.checked })} className="accent-amber-500" />Look for smaller releases
          </label>
          {d.automation.enabled && d.automation.replaced_still_on.length === 0 && (
            <button onClick={() => takeover.mutate(true)} className="text-xs text-zinc-500 hover:text-zinc-300">Turn the separate automations back on</button>
          )}
        </div>
      )}
    </div>
  )
}
