import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import clsx from 'clsx'
import { Check, CircleDashed, Clock, Eye, GitCompare, Loader2, Play, TriangleAlert, Undo2, Zap } from 'lucide-react'
import { api } from '../lib/api'
import { fmtTime } from '../lib/subs'

export type GoalRow = {
  key: string; label: string; state: 'ok' | 'ready' | 'working' | 'missing' | 'needs_you'; text: string; how?: string | null; warn?: string | null
  subtitle_id?: number | null; file?: string | null; media_file_id?: number; score?: number | null
}
export type GoalState = 'done' | 'ready' | 'needs_you' | 'working'
type Version = {
  id: number; language: string | null; origin: 'embedded' | 'external'; name: string; label: string; how: string | null; lines: number; at: string
  in_use: boolean; approved: boolean; other_release: boolean
}
type Try = { language: string; provider: string; release: string; score: number; result: string; note: string | null; at: string }
type Goal = { state: GoalState; next: string | null; rows: GoalRow[]; versions: Version[]; tries: Try[] }
type Compare = {
  old: { label: string; lines: number }; new: { label: string; lines: number }; removed: number; added: number; edited: number
  shift: number | null; drift: number | null; at_start: number | null; at_end: number | null; changes: { t: number; old: string | null; new: string | null }[]
}

export const STATE: Record<GoalState, { label: string; pill: string; dot: string }> = {
  done: { label: 'Done', pill: 'bg-emerald-500/15 text-emerald-300', dot: 'bg-emerald-400' },
  ready: { label: 'Ready for you', pill: 'bg-sky-500/15 text-sky-200', dot: 'bg-sky-400' },
  needs_you: { label: 'Needs you', pill: 'bg-amber-500/15 text-amber-200', dot: 'bg-amber-400' },
  working: { label: 'On the way', pill: 'bg-zinc-800 text-zinc-300', dot: 'bg-zinc-500' },
}
const ROW_DOT: Record<GoalRow['state'], string> = {
  ok: 'bg-emerald-400', ready: 'bg-sky-400', needs_you: 'bg-amber-400', missing: 'bg-amber-400/60', working: 'bg-zinc-600',
}
const SHORT: Record<string, string> = { container: 'MKV', audio: 'Audio', inside: 'Inside' }
const LANG: Record<string, string> = { en: 'English', sv: 'Swedish' }

/** The five requirements as one short line, for lists. */
export function GoalDots({ rows }: { rows: GoalRow[] }) {
  return (
    <span className="flex flex-wrap gap-x-3 gap-y-1">
      {rows.map((r) => (
        <span key={r.key} title={`${r.label}: ${r.text}`} className={clsx('inline-flex items-center gap-1 text-xs', r.state === 'ok' ? 'text-zinc-500' : 'text-zinc-300')}>
          <span className={clsx('h-2 w-2 rounded-full', ROW_DOT[r.state])} />{SHORT[r.key] ?? r.key.toUpperCase()}
        </span>
      ))}
    </span>
  )
}

function RowIcon({ state }: { state: GoalRow['state'] }) {
  if (state === 'ok') return <Check size={18} className="text-emerald-400" />
  if (state === 'ready') return <Eye size={18} className="text-sky-300" />
  if (state === 'needs_you') return <TriangleAlert size={18} className="text-amber-300" />
  if (state === 'missing') return <CircleDashed size={18} className="text-amber-300/70" />
  return <Clock size={18} className="text-zinc-500" />
}

export default function GoalView({ itemId }: { itemId: number }) {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['goal', itemId], queryFn: () => api<Goal>(`/items/${itemId}/goal`) })
  const jobs = useQuery({ queryKey: ['jobs'], queryFn: () => api<{ id: number; status: string; message?: string }[]>('/jobs') })
  const done = () => qc.invalidateQueries({ queryKey: ['goal', itemId] })
  const run = useMutation({ mutationFn: () => api<{ job_id: number }>(`/items/${itemId}/goal/run`, { method: 'POST' }), onSuccess: done })
  const finish = useMutation({ mutationFn: () => api<{ job_id: number }>('/goals/approve', { method: 'POST', json: { item_ids: [itemId], now: true } }), onSuccess: done })
  const approve = useMutation({ mutationFn: (v: { id: number; approved: boolean }) => api(`/subtitles/${v.id}/approve`, { method: 'POST', json: { approved: v.approved } }), onSuccess: done })
  const jobId = finish.data?.job_id ?? run.data?.job_id
  const job = (jobs.data ?? []).find((j) => j.id === jobId && ['queued', 'running', 'paused'].includes(j.status))
  const d = q.data
  if (!d) return <p className="text-sm text-zinc-500">{q.error ? String((q.error as Error).message) : 'Loading…'}</p>
  const busy = !!job || run.isPending || finish.isPending

  return (
    <div className="max-w-5xl space-y-6">
      <div className="flex flex-wrap items-center gap-3">
        <span className={clsx('rounded-full px-3 py-1 text-sm font-medium', STATE[d.state].pill)}>{STATE[d.state].label}</span>
        <span className="min-w-0 flex-1 text-sm text-zinc-400">
          {job ? <span className="inline-flex items-center gap-2 text-zinc-200"><Loader2 size={14} className="animate-spin" />{job.message ?? 'Starting…'}</span> : d.next}
        </span>
        {d.state === 'ready' && (
          <button onClick={() => finish.mutate()} disabled={busy} title="Approves both subtitles, then rewrites the video once without the tracks inside it"
            className="inline-flex items-center gap-1.5 rounded-lg bg-amber-500 px-3 py-1.5 text-sm font-medium text-zinc-950 hover:bg-amber-400 disabled:opacity-50">
            <Check size={15} />Looks good, finish it
          </button>
        )}
        {(d.state === 'working' || d.state === 'needs_you') && (
          <button onClick={() => run.mutate()} disabled={busy} title="Do everything that can be done now, also what normally waits for the night"
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-sm text-zinc-200 hover:border-zinc-500 disabled:opacity-50">
            <Zap size={15} />Do it now
          </button>
        )}
      </div>

      <div className="divide-y divide-zinc-800 rounded-xl border border-zinc-800 bg-zinc-900/50">
        {d.rows.map((r) => (
          <div key={r.key} className="grid grid-cols-[1.5rem_9.5rem_minmax(0,1fr)_auto] items-center gap-3 px-4 py-3">
            <RowIcon state={r.state} />
            <span className="text-sm font-medium text-zinc-100">{r.label}</span>
            <div className="min-w-0 text-sm">
              <div className={r.state === 'needs_you' || r.warn ? 'text-amber-200' : 'text-zinc-300'}>{r.text}</div>
              {r.how && r.file && <div className="mt-0.5 text-xs text-zinc-500">{r.how}</div>}
            </div>
            <div className="flex gap-2 text-xs">
              {r.file && r.media_file_id && (
                <Link to={`/lab?item=${itemId}&sub=${encodeURIComponent(`${r.media_file_id}:${r.file}`)}`} title="Play the film with this subtitle on top"
                  className="inline-flex items-center gap-1 rounded border border-zinc-700 px-2 py-1 text-zinc-300 hover:border-zinc-500"><Play size={12} />Watch</Link>
              )}
              {r.subtitle_id && r.state === 'ready' && (
                <button onClick={() => approve.mutate({ id: r.subtitle_id!, approved: true })} disabled={approve.isPending}
                  className="inline-flex items-center gap-1 rounded border border-emerald-500/50 px-2 py-1 text-emerald-300 hover:bg-emerald-500/10"><Check size={12} />Approve</button>
              )}
              {r.subtitle_id && r.state === 'ok' && (
                <button onClick={() => approve.mutate({ id: r.subtitle_id!, approved: false })} disabled={approve.isPending} title="Curatarr may change it again"
                  className="rounded border border-zinc-800 px-2 py-1 text-zinc-500 hover:border-zinc-600 hover:text-zinc-300">Take back approval</button>
              )}
              {r.state === 'needs_you' && (r.key === 'en' || r.key === 'sv') && (
                <Link to={`/item/${itemId}?tab=subtitles`} reloadDocument className="rounded border border-amber-500/40 px-2 py-1 text-amber-200 hover:bg-amber-500/10">Find one</Link>
              )}
            </div>
          </div>
        ))}
      </div>
      {(finish.error || run.error || approve.error) && <p className="text-sm text-red-300">{String(((finish.error || run.error || approve.error) as Error).message)}</p>}

      <History versions={d.versions} itemId={itemId} />

      {d.tries.length > 0 && (
        <section>
          <h3 className="text-sm font-semibold text-zinc-200">Weaker matches tried against the film's timing</h3>
          <div className="mt-2 divide-y divide-zinc-800/70 text-sm">
            {d.tries.map((t, i) => (
              <div key={i} className="grid grid-cols-[5rem_minmax(0,1fr)_minmax(0,1fr)] gap-3 py-1.5">
                <span className={t.result === 'fits' ? 'text-emerald-300' : 'text-zinc-500'}>{t.result === 'fits' ? 'Fits' : t.result === 'failed' ? 'Failed' : 'No'}</span>
                <span className="truncate text-zinc-300" title={t.release}>{LANG[t.language] ?? t.language} · {t.score} % · {t.release || t.provider}</span>
                <span className="text-zinc-500">{t.note}</span>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  )
}

function History({ versions, itemId }: { versions: Version[]; itemId: number }) {
  const qc = useQueryClient()
  const [pair, setPair] = useState<[number, number] | null>(null)
  const [asking, setAsking] = useState<number | null>(null)
  const restore = useMutation({
    mutationFn: (id: number) => api<{ name: string }>(`/subversions/${id}/restore`, { method: 'POST' }),
    onSuccess: () => { setAsking(null); setPair(null); qc.invalidateQueries({ queryKey: ['goal', itemId] }); qc.invalidateQueries({ queryKey: ['item-subs', itemId] }) },
  })
  if (!versions.length) return null
  const langs = [...new Set(versions.map((v) => v.language ?? '?'))].sort((a, b) => Number(!LANG[a]) - Number(!LANG[b]) || a.localeCompare(b))
  return (
    <section className="space-y-5">
      <div>
        <h3 className="text-sm font-semibold text-zinc-200">Subtitle history</h3>
        <p className="text-xs text-zinc-500">Every version is kept, also the ones that were inside the video. Compare any of them, or put one back.</p>
      </div>
      {langs.map((l) => {
        const list = versions.filter((v) => (v.language ?? '?') === l)
        const now = list.find((v) => v.in_use)
        return (
          <div key={l}>
            <h4 className="mb-1 text-xs font-medium uppercase tracking-wide text-zinc-500">{LANG[l] ?? l.toUpperCase()}</h4>
            <div className="divide-y divide-zinc-800/70 rounded-xl border border-zinc-800">
              {list.map((v) => (
                <div key={v.id} className="px-4 py-2.5">
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                    <div className="min-w-0 flex-1">
                      <div className={clsx('text-sm', v.in_use ? 'text-zinc-100' : 'text-zinc-300')}>{v.how ?? (v.origin === 'embedded' ? v.label : 'As it was found')}</div>
                      <div className="text-xs text-zinc-500">{v.how || v.origin === 'external' ? `${v.label} · ` : ''}{v.lines} lines · {new Date(v.at).toLocaleString()}</div>
                    </div>
                    {v.in_use && <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-xs text-emerald-300">In use{v.approved ? ', approved' : ''}</span>}
                    {v.other_release && <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-xs text-zinc-400" title="Belonged to an earlier video file">Earlier file</span>}
                    {!v.in_use && (
                      <span className="flex gap-2 text-xs">
                        {now && (
                          <button onClick={() => setPair(pair?.[0] === v.id ? null : [v.id, now.id])}
                            className={clsx('inline-flex items-center gap-1 rounded border px-2 py-1', pair?.[0] === v.id ? 'border-amber-500/60 text-amber-200' : 'border-zinc-700 text-zinc-300 hover:border-zinc-500')}>
                            <GitCompare size={12} />Compare with the one in use</button>
                        )}
                        {asking === v.id ? (
                          <>
                            <button onClick={() => restore.mutate(v.id)} disabled={restore.isPending} className="rounded bg-amber-500 px-2 py-1 font-medium text-zinc-950 hover:bg-amber-400">Yes, use it</button>
                            <button onClick={() => setAsking(null)} className="rounded border border-zinc-700 px-2 py-1 text-zinc-300 hover:border-zinc-500">Cancel</button>
                          </>
                        ) : LANG[l] && (
                          <button onClick={() => setAsking(v.id)} title="Becomes the subtitle next to the video, approved by you, so nothing changes it"
                            className="inline-flex items-center gap-1 rounded border border-zinc-700 px-2 py-1 text-zinc-300 hover:border-zinc-500"><Undo2 size={12} />Put this back</button>
                        )}
                      </span>
                    )}
                  </div>
                  {pair?.[0] === v.id && <Diff pair={pair} />}
                </div>
              ))}
            </div>
          </div>
        )
      })}
      {restore.error && <p className="text-sm text-red-300">{String((restore.error as Error).message)}</p>}
    </section>
  )
}

const signed = (n: number) => `${n > 0 ? '+' : ''}${n} s`

function Diff({ pair }: { pair: [number, number] }) {
  const q = useQuery({ queryKey: ['subdiff', ...pair], queryFn: () => api<Compare>(`/subversions/${pair[0]}/compare/${pair[1]}`) })
  const [shown, setShown] = useState(40)
  const c = q.data
  if (!c) return <p className="mt-2 text-xs text-zinc-500">{q.error ? String((q.error as Error).message) : 'Comparing…'}</p>
  const timing = c.shift == null ? null : Math.abs(c.drift ?? 0) > 1 && c.at_start != null && c.at_end != null
    ? `Timing moved ${signed(c.at_start)} at the start and ${signed(c.at_end)} at the end`
    : Math.abs(c.shift) >= 0.05 ? `Timing moved ${signed(c.shift)}` : 'Same timing'
  const text = [c.removed && `${c.removed} lines removed`, c.edited && `${c.edited} changed`, c.added && `${c.added} added`].filter(Boolean).join(', ') || 'Same text'
  return (
    <div className="mt-3 rounded-lg bg-zinc-950/60 p-3">
      <p className="text-sm text-zinc-200">{text}. {timing}.</p>
      {c.changes.length > 0 && (
        <div className="mt-2 max-h-96 overflow-y-auto">
          <div className="grid grid-cols-[4.5rem_1fr_1fr] gap-x-3 pb-1 text-xs text-zinc-500"><span /><span>This version</span><span>In use now</span></div>
          {c.changes.slice(0, shown).map((x, i) => (
            <div key={i} className="grid grid-cols-[4.5rem_1fr_1fr] gap-x-3 border-t border-zinc-800/60 py-1 text-sm">
              <span className="font-mono text-xs text-zinc-500">{fmtTime(x.t)}</span>
              <span className={clsx('whitespace-pre-line', x.old == null ? 'text-zinc-600' : 'text-red-200')}>{x.old ?? '–'}</span>
              <span className={clsx('whitespace-pre-line', x.new == null ? 'text-zinc-600' : 'text-emerald-200')}>{x.new ?? '–'}</span>
            </div>
          ))}
          {c.changes.length > shown && <button onClick={() => setShown(shown + 200)} className="mt-2 text-xs text-zinc-400 hover:text-zinc-200">Show more ({c.changes.length - shown} left)</button>}
        </div>
      )}
    </div>
  )
}
