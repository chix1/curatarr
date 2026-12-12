import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import clsx from 'clsx'
import { Check, Lock, Unlock, X } from 'lucide-react'
import { api, type Item } from '../lib/api'

type Checklist = {
  item_id: number; kind: string; done: boolean; bazarr: string
  checks: { key: string; label: string; ok: boolean; detail: string | null }[]
  arr: { kind: 'radarr' | 'sonarr'; monitored: boolean } | null
  lock: { locked_at: string; state: 'ok' | 'changed'; note: string | null } | null
}

/** "Lock as final" for a movie or episode: what's done, what isn't, and what locking does. */
export function FinalButton({ item }: { item: Item }) {
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const q = useQuery({ queryKey: ['final', item.id], queryFn: () => api<Checklist>(`/items/${item.id}/final`), enabled: open })
  const set = useMutation({
    mutationFn: (locked: boolean) => api<{ notes: string[] }>(`/items/${item.id}/final`, { method: 'POST', json: { locked } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['final', item.id] }); qc.invalidateQueries({ queryKey: ['item', item.id] }); qc.invalidateQueries({ queryKey: ['items'] }) },
  })
  const f = item.final
  const arr = item.kind === 'movie' ? 'Radarr' : 'Sonarr'
  return (
    <div className="relative">
      <button onClick={() => setOpen(!open)}
        className={clsx('inline-flex items-center gap-2 rounded-lg border px-3 py-1.5 text-sm',
          f?.state === 'changed' ? 'border-amber-500/60 bg-amber-500/10 text-amber-200'
            : f ? 'border-emerald-500/50 bg-emerald-500/10 text-emerald-300' : 'border-zinc-700 bg-zinc-900 text-zinc-200 hover:border-zinc-500')}>
        <Lock size={14} />{f?.state === 'changed' ? 'Final · file changed' : f ? 'Final' : 'Lock as final'}
      </button>
      {open && (
        <div className="absolute right-0 z-30 mt-2 w-[26rem] rounded-xl border border-zinc-700 bg-zinc-950 p-4 text-sm shadow-2xl">
          <div className="flex items-center gap-2">
            <span className="font-medium text-zinc-100">{f ? `Locked as final ${f.locked_at.slice(0, 10)}` : 'Lock as final'}</span>
            <button onClick={() => setOpen(false)} className="ml-auto text-zinc-500 hover:text-zinc-200"><X size={14} /></button>
          </div>
          {f?.note && <p className="mt-1 text-xs text-amber-300">{f.note}. Check it, then lock again to accept the new file.</p>}
          {!q.data ? <p className="mt-2 text-xs text-zinc-500">Checking…</p> : (
            <>
              <ul className="mt-3 space-y-1">
                {q.data.checks.map((c) => (
                  <li key={c.key} className="flex items-center gap-2 text-xs">
                    {c.ok ? <Check size={13} className="text-emerald-400" /> : <X size={13} className="text-amber-400" />}
                    <span className={c.ok ? 'text-zinc-300' : 'text-zinc-200'}>{c.label}</span>
                    {c.detail && <span className="text-zinc-500">· {c.detail}</span>}
                  </li>
                ))}
              </ul>
              <p className="mt-3 text-xs text-zinc-500">
                {f ? <>Unlocking {q.data.arr ? `monitors it again in ${arr} if it was monitored before` : 'only removes the mark'}. Bazarr stays locked while a subtitle is approved.</>
                  : <>Locking {q.data.arr ? `unmonitors it in ${arr}${q.data.arr.monitored ? '' : ' (already unmonitored)'}` : `marks it (not in ${arr})`}, locks it in Bazarr
                    {item.kind === 'episode' ? ' (the whole series)' : ''}, and checks every hour that it stays that way and that the file doesn't change.</>}
              </p>
              <div className="mt-3 flex items-center justify-end gap-2">
                {f && <button onClick={() => set.mutate(false)} disabled={set.isPending} className="inline-flex items-center gap-1 rounded border border-zinc-700 px-2.5 py-1 text-xs text-zinc-300 hover:border-zinc-500"><Unlock size={12} />Unlock</button>}
                {(!f || f.state === 'changed') && (
                  <button onClick={() => set.mutate(true)} disabled={set.isPending}
                    className="inline-flex items-center gap-1 rounded bg-emerald-500 px-2.5 py-1 text-xs font-medium text-zinc-950 hover:bg-emerald-400">
                    <Lock size={12} />{f ? 'Lock again' : q.data.done ? 'Lock as final' : 'Lock anyway'}
                  </button>
                )}
              </div>
              {set.data?.notes && <p className="mt-2 text-xs text-zinc-400">{set.data.notes.join(' · ')}</p>}
              {set.error && <p className="mt-2 text-xs text-red-300">{String((set.error as Error).message)}</p>}
            </>
          )}
        </div>
      )}
    </div>
  )
}

/** On a series: lock the episodes that are done (or all of them). */
export function FinalSeriesButton({ item }: { item: Item }) {
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const run = useMutation({
    mutationFn: (onlyDone: boolean) => api<{ job_id: number }>(`/items/${item.id}/final/episodes`, { method: 'POST', json: { only_done: onlyDone } }),
    onSuccess: () => { setOpen(false); setTimeout(() => { qc.invalidateQueries({ queryKey: ['item', item.id] }); qc.invalidateQueries({ queryKey: ['items'] }) }, 2000) },
  })
  const eps = item.episodes ?? []
  const n = eps.filter((e) => e.final_state).length
  const changed = eps.filter((e) => e.final_state === 'changed').length
  return (
    <div className="relative">
      <button onClick={() => setOpen(!open)}
        className={clsx('inline-flex items-center gap-2 rounded-lg border px-3 py-1.5 text-sm',
          changed ? 'border-amber-500/60 bg-amber-500/10 text-amber-200' : n && n === eps.length ? 'border-emerald-500/50 bg-emerald-500/10 text-emerald-300' : 'border-zinc-700 bg-zinc-900 text-zinc-200 hover:border-zinc-500')}>
        <Lock size={14} />{n ? `${n}/${eps.length} final` : 'Lock episodes'}{changed ? ` · ${changed} changed` : ''}
      </button>
      {open && (
        <div className="absolute right-0 z-30 mt-2 w-[24rem] rounded-xl border border-zinc-700 bg-zinc-950 p-4 text-sm shadow-2xl">
          <p className="text-xs text-zinc-400">Each episode is unmonitored in Sonarr and the series is locked in Bazarr. Open an episode to see its checklist or unlock it.</p>
          <div className="mt-3 flex justify-end gap-2">
            <button onClick={() => run.mutate(false)} disabled={run.isPending} className="rounded border border-zinc-700 px-2.5 py-1 text-xs text-zinc-300 hover:border-zinc-500">Lock all episodes</button>
            <button onClick={() => run.mutate(true)} disabled={run.isPending} className="rounded bg-emerald-500 px-2.5 py-1 text-xs font-medium text-zinc-950 hover:bg-emerald-400">Lock the episodes that are done</button>
          </div>
        </div>
      )}
    </div>
  )
}
