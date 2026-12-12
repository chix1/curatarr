import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import clsx from 'clsx'
import { Film, Trash2, Undo2 } from 'lucide-react'
import { api } from '../lib/api'
import type { Cleanup, CleanupOverview, CleanupTitle, StripFile, StripOverview } from '../lib/subs'

const viaText = { bazarr: 'by Bazarr', curatarr: 'by Curatarr' }

/** On a title: the external subtitle files that can go, and the ones in the trash. */
export function CleanupPanel({ itemId }: { itemId: number }) {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['subclean', itemId], queryFn: () => api<Cleanup>(`/items/${itemId}/subtitles/cleanup`) })
  const refresh = () => { qc.invalidateQueries({ queryKey: ['subclean', itemId] }); qc.invalidateQueries({ queryKey: ['item-subs', itemId] }) }
  const remove = useMutation({
    mutationFn: (ids?: number[]) => api<{ job_id: number }>(`/items/${itemId}/subtitles/cleanup`, { method: 'POST', json: ids ? { ids } : {} }),
    onSuccess: () => setTimeout(refresh, 800),
  })
  const restore = useMutation({
    mutationFn: (id: number) => api(`/subtitles/trash/${id}/restore`, { method: 'POST' }),
    onSuccess: refresh,
  })
  const d = q.data
  if (!d || (d.external.length === 0 && d.trash.length === 0)) return null
  return (
    <section className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4">
      <div className="flex flex-wrap items-center gap-3">
        <h3 className="text-sm font-semibold text-zinc-100">Extra subtitles</h3>
        <span className="text-xs text-zinc-500">
          {d.ready ? `${d.ready} can go` : d.external.length ? 'Nothing can go yet' : 'One per language'}
          {d.trash.length > 0 && ` · ${d.trash.length} in the trash`}
        </span>
        {d.ready > 0 && (
          <button onClick={() => remove.mutate(undefined)} disabled={remove.isPending}
            className="ml-auto flex items-center gap-1 rounded bg-amber-500 px-2.5 py-1 text-xs font-medium text-zinc-950 hover:bg-amber-400">
            <Trash2 size={12} />Remove {d.ready}
          </button>
        )}
      </div>
      {d.external.length > 0 && (
        <table className="mt-2 w-full text-sm">
          <tbody>
            {d.external.map((e) => (
              <tr key={e.subtitle_id} className="border-t border-zinc-800/80 align-top">
                <td className="w-10 py-1.5 pr-2 text-xs font-semibold uppercase text-zinc-400">{e.language ?? '??'}</td>
                <td className="py-1.5 pr-3 font-mono text-xs text-zinc-300">{e.name}</td>
                <td className="py-1.5 pr-3 text-xs text-zinc-400">
                  {e.reason}{e.same_as_winner != null && ['duplicate', 'sdh_copy', 'alternative'].includes(e.role) ? ` · ${Math.round(e.same_as_winner * 100)}% same text` : ''}
                  {e.keeps && <div className="text-zinc-500">stays: <span className="font-mono">{e.keeps}</span></div>}
                </td>
                <td className="whitespace-nowrap py-1.5 text-right text-xs">
                  {e.ready
                    ? <button onClick={() => remove.mutate([e.subtitle_id])} disabled={remove.isPending} className="text-zinc-400 hover:text-red-300">Remove</button>
                    : <span className="text-zinc-500">{e.why_not}</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {d.trash.length > 0 && (
        <div className="mt-3 space-y-1 border-t border-zinc-800/80 pt-2 text-xs">
          {d.trash.map((t) => (
            <div key={t.id} className="flex items-center gap-3 text-zinc-500">
              <Trash2 size={12} />
              <span className="font-mono text-zinc-400">{t.name}</span>
              <span>{t.reason.toLowerCase()} · removed {t.removed_at.slice(0, 10)} {viaText[t.via]}</span>
              <button onClick={() => restore.mutate(t.id)} disabled={restore.isPending}
                className="ml-auto flex items-center gap-1 text-zinc-400 hover:text-zinc-100"><Undo2 size={12} />Put back</button>
            </div>
          ))}
          {restore.error && <p className="text-red-300">{String((restore.error as Error).message)}</p>}
        </div>
      )}
    </section>
  )
}

function titleName(t: CleanupTitle) {
  return t.kind === 'episode'
    ? `${t.show_title ?? ''} · S${String(t.season).padStart(2, '0')}E${String(t.episode).padStart(2, '0')} ${t.title}`
    : `${t.title}${t.year ? ` (${t.year})` : ''}`
}

/** On the Subtitles page: every title with extra files, and one button for all that are ready. */
export function CleanupList() {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['subclean-overview'], queryFn: () => api<CleanupOverview>('/subtitles/cleanup') })
  const [waiting, setWaiting] = useState(false)
  const all = useMutation({
    mutationFn: () => api<{ job_id: number }>('/subtitles/cleanup', { method: 'POST' }),
    onSuccess: () => setTimeout(() => qc.invalidateQueries({ queryKey: ['subclean-overview'] }), 1500),
  })
  const d = q.data
  if (!d) return null
  const rows = d.titles.filter((t) => waiting ? t.waiting > 0 : t.ready > 0)
  return (
    <div className="mt-4">
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <button onClick={() => setWaiting(false)} className={clsx('rounded-full border px-2.5 py-1 text-xs', !waiting ? 'border-amber-500/50 bg-amber-500/10 text-amber-200' : 'border-zinc-800 text-zinc-400')}>
          Can go <span className="text-zinc-500">{d.ready}</span>
        </button>
        <button onClick={() => setWaiting(true)} className={clsx('rounded-full border px-2.5 py-1 text-xs', waiting ? 'border-amber-500/50 bg-amber-500/10 text-amber-200' : 'border-zinc-800 text-zinc-400')}>
          Waiting for approval <span className="text-zinc-500">{d.waiting}</span>
        </button>
        <span className="text-xs text-zinc-500">{d.in_trash} in the trash, kept {d.trash_days} days</span>
        {d.ready > 0 && (
          <button onClick={() => all.mutate()} disabled={all.isPending}
            className="ml-auto flex items-center gap-1 rounded bg-amber-500 px-2.5 py-1 text-xs font-medium text-zinc-950 hover:bg-amber-400">
            <Trash2 size={12} />Remove {d.ready} files
          </button>
        )}
      </div>
      <div className="mt-3 divide-y divide-zinc-800/80 border-y border-zinc-800/80">
        {rows.map((t) => (
          <Link key={t.id} to={`/item/${t.id}?tab=subtitles`} className="grid grid-cols-[minmax(0,16rem)_minmax(0,1fr)] gap-4 px-1 py-2.5 hover:bg-zinc-900/60">
            <div className="truncate text-sm text-zinc-100">{titleName(t)}</div>
            <div className="min-w-0 space-y-0.5 text-xs">
              {t.files.filter((f) => f.ready !== waiting).map((f, i) => (
                <div key={i} className="truncate text-zinc-400">
                  <span className="mr-2 font-semibold uppercase text-zinc-500">{f.language ?? '??'}</span>
                  <span className="font-mono text-zinc-300">{f.name}</span>
                  <span className="ml-2 text-zinc-500">{f.reason.toLowerCase()}{!f.ready && f.why_not ? ` · ${f.why_not.toLowerCase()}` : ''}</span>
                </div>
              ))}
            </div>
          </Link>
        ))}
        {rows.length === 0 && <p className="py-8 text-center text-sm text-zinc-500">Nothing here.</p>}
      </div>
    </div>
  )
}

const fmtSize = (b?: number | null) => b == null ? '' : b > 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.round(b / 1e6)} MB`

/** Embedded subtitle tracks whose language has an approved external file: removed by rewriting the MKV. */
export function EmbeddedPanel({ itemId }: { itemId: number }) {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['strip', itemId], queryFn: () => api<{ files: StripFile[]; history: { id: number; file: string; at: string; removed: { track: number; language: string; replaced_by: string }[] }[] }>(`/items/${itemId}/subtitles/embedded-strip`) })
  const jobsQ = useQuery({ queryKey: ['jobs'], queryFn: () => api<{ id: number; kind: string; status: string; message?: string }[]>('/jobs') })
  const job = (jobsQ.data ?? []).find((j) => j.kind === `strip:${itemId}` && ['queued', 'running', 'paused'].includes(j.status))
  const [asking, setAsking] = useState(false)
  const run = useMutation({
    mutationFn: () => api<{ job_id: number }>(`/items/${itemId}/subtitles/embedded-strip`, { method: 'POST' }),
    onSuccess: () => { setAsking(false); qc.invalidateQueries({ queryKey: ['jobs'] }) },
  })
  const d = q.data
  if (!d || (d.files.length === 0 && d.history.length === 0)) return null
  const ready = d.files.filter((f) => f.ready)
  return (
    <section className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4">
      <div className="flex flex-wrap items-center gap-3">
        <h3 className="text-sm font-semibold text-zinc-100">Embedded tracks</h3>
        <span className="text-xs text-zinc-500">Replaced by approved external files · removed by rewriting the MKV (mkvmerge, no re-encoding)</span>
        <div className="ml-auto flex items-center gap-2 text-xs">
          {job ? <span className="animate-pulse text-amber-200">{job.message ?? 'Rewriting…'}</span>
            : ready.length > 0 && (asking ? (
              <>
                <span className="text-zinc-300">Write a new copy of {ready.length === 1 ? ready[0].file : `${ready.length} files`} ({fmtSize(ready.reduce((n, f) => n + (f.size ?? 0), 0))})?</span>
                <button onClick={() => setAsking(false)} className="rounded border border-zinc-700 px-2 py-1 text-zinc-300 hover:border-zinc-500">Cancel</button>
                <button onClick={() => run.mutate()} disabled={run.isPending} className="rounded bg-amber-500 px-2.5 py-1 font-medium text-zinc-950 hover:bg-amber-400">Remove</button>
              </>
            ) : (
              <button onClick={() => setAsking(true)} className="flex items-center gap-1 rounded bg-amber-500 px-2.5 py-1 font-medium text-zinc-950 hover:bg-amber-400">
                <Film size={12} />Remove from the video file
              </button>
            ))}
        </div>
      </div>
      {d.files.map((f) => (
        <div key={f.media_file_id} className="mt-2 border-t border-zinc-800/80 pt-2 text-xs">
          <div className="flex items-center gap-2">
            <span className="font-mono text-zinc-300">{f.file}</span>
            <span className="text-zinc-500">{fmtSize(f.size)}</span>
            {!f.ready && <span className="ml-auto text-amber-300/90">{f.why_not}</span>}
          </div>
          {f.tracks.map((t) => (
            <div key={t.subtitle_id} className="mt-0.5 text-zinc-400">
              <span className="mr-2 font-semibold uppercase text-zinc-500">{t.language}</span>
              Track {Number(t.ref) + 1}{t.title ? ` “${t.title}”` : ''} · {t.format}{t.forced ? ' · forced' : ''}{t.sdh ? ' · SDH' : ''}
              <span className="text-zinc-500"> → stays as <span className="font-mono">{t.replaced_by}</span></span>
            </div>
          ))}
        </div>
      ))}
      {d.history.length > 0 && (
        <div className="mt-3 space-y-0.5 border-t border-zinc-800/80 pt-2 text-xs text-zinc-500">
          {d.history.map((h) => (
            <div key={h.id}>{h.at.slice(0, 10)} · {h.file}: removed {h.removed.map((r) => `${r.language.toUpperCase()} (track ${r.track})`).join(', ')}</div>
          ))}
        </div>
      )}
      {run.error && <p className="mt-2 text-xs text-red-300">{String((run.error as Error).message)}</p>}
    </section>
  )
}

/** On the Subtitles page: every file with replaced embedded tracks, and one button for all ready. */
export function EmbeddedList() {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['strip-overview'], queryFn: () => api<StripOverview>('/subtitles/embedded-strip') })
  const [asking, setAsking] = useState(false)
  const all = useMutation({
    mutationFn: () => api<{ job_id: number }>('/subtitles/embedded-strip', { method: 'POST' }),
    onSuccess: () => { setAsking(false); setTimeout(() => qc.invalidateQueries({ queryKey: ['strip-overview'] }), 2000) },
  })
  const d = q.data
  if (!d) return null
  const size = d.titles.flatMap((t) => t.files).filter((f) => f.ready).reduce((n, f) => n + (f.size ?? 0), 0)
  return (
    <div className="mt-4">
      <div className="flex flex-wrap items-center gap-3 text-xs text-zinc-500">
        <span>{d.ready_files} file{d.ready_files === 1 ? '' : 's'} ready · {d.done} rewritten so far · hard-linked files wait until the torrent is gone</span>
        {d.ready_files > 0 && (asking ? (
          <span className="ml-auto flex items-center gap-2">
            <span className="text-zinc-300">Write {d.ready_files === 1 ? 'a new copy of 1 file' : `new copies of ${d.ready_files} files`} ({fmtSize(size)} in all)?</span>
            <button onClick={() => setAsking(false)} className="rounded border border-zinc-700 px-2 py-1 text-zinc-300 hover:border-zinc-500">Cancel</button>
            <button onClick={() => all.mutate()} disabled={all.isPending} className="rounded bg-amber-500 px-2.5 py-1 font-medium text-zinc-950 hover:bg-amber-400">Remove</button>
          </span>
        ) : (
          <button onClick={() => setAsking(true)} className="ml-auto flex items-center gap-1 rounded bg-amber-500 px-2.5 py-1 font-medium text-zinc-950 hover:bg-amber-400">
            <Film size={12} />Remove from {d.ready_files} file{d.ready_files === 1 ? '' : 's'}
          </button>
        ))}
      </div>
      <div className="mt-3 divide-y divide-zinc-800/80 border-y border-zinc-800/80">
        {d.titles.map((t) => (
          <Link key={t.id} to={`/item/${t.id}?tab=subtitles`} className="grid grid-cols-[minmax(0,16rem)_minmax(0,1fr)] gap-4 px-1 py-2.5 hover:bg-zinc-900/60">
            <div className="truncate text-sm text-zinc-100">{titleName(t as unknown as CleanupTitle)}</div>
            <div className="min-w-0 space-y-0.5 text-xs">
              {t.files.map((f) => (
                <div key={f.media_file_id} className="truncate text-zinc-400">
                  <span className="font-mono text-zinc-300">{f.file}</span>
                  <span className="ml-2 text-zinc-500">{f.tracks.map((x) => x.language.toUpperCase()).join(', ')} · {fmtSize(f.size)}</span>
                  {!f.ready && <span className="ml-2 text-amber-300/90">{f.why_not}</span>}
                </div>
              ))}
            </div>
          </Link>
        ))}
        {d.titles.length === 0 && <p className="py-8 text-center text-sm text-zinc-500">Nothing to remove.</p>}
      </div>
    </div>
  )
}
