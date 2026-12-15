import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, ChevronRight, Loader2, Search } from 'lucide-react'
import clsx from 'clsx'
import { api, imageUrl } from '../lib/api'
import { CuratePanel } from '../components/CuratePanel'

type Action = { label: string; post?: string; body?: unknown; to?: string }
type Problem = { code: string; group: string; severity: 'error' | 'warning' | 'info'; label: string; detail: string | null; actions: Action[] }
type Row = { item_id: number | null; poster_id: number | null; name: string; kind: string; problems: Problem[] }
type Inbox = { rows: Row[]; counts: Record<string, number>; groups: Record<string, string>; total: number }

const DOT = { error: 'bg-red-400', warning: 'bg-amber-400', info: 'bg-sky-400' }
const CHIP = { error: 'bg-red-500/15 text-red-200', warning: 'bg-amber-500/15 text-amber-200', info: 'bg-sky-500/10 text-sky-200' }

// What a whole group can be done in one go, and where its full list lives.
const BULK: Record<string, { label: string; post: string; body?: unknown; hint: string }[]> = {
  match: [
    { label: 'Match all wrong movies to Radarr', post: '/unmatched/fix-wrong?kind=movie', hint: 'By id; a match whose id turns out wrong is undone' },
    { label: 'Match all wrong series to Sonarr', post: '/unmatched/fix-wrong?kind=show', hint: 'By id; a match whose id turns out wrong is undone' },
  ],
  subtitles: [
    { label: 'Search Bazarr for all missing', post: '/fixes/subtitles/bazarr?kind=missing', hint: 'One search per missing language' },
    { label: 'Search Bazarr for all poor', post: '/fixes/subtitles/bazarr?kind=poor', hint: 'A new subtitle is kept only if it scores higher' },
  ],
  file: [{ label: 'Replace all damaged', post: '/fixes/damaged/replace', body: {}, hint: 'Deleted only once a replacement is found; subtitles are kept and put back' }],
}
const FULL: Record<string, string> = { match: '/unmatched', subtitles: '/subtitles', file: '/fixes/details', picture: '/fixes/details' }

function ActionButton({ a }: { a: Action }) {
  const qc = useQueryClient()
  const m = useMutation({
    mutationFn: () => api(a.post!, { method: 'POST', json: a.body ?? {} }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['inbox'] }); qc.invalidateQueries({ queryKey: ['curate'] }) },
  })
  const cls = 'inline-flex shrink-0 items-center gap-1 rounded-md border px-2 py-0.5 text-xs'
  if (a.to) return <Link to={a.to} className={clsx(cls, 'border-zinc-700 text-zinc-300 hover:border-zinc-500')}>{a.label}<ChevronRight size={12} /></Link>
  return (
    <button onClick={() => m.mutate()} disabled={m.isPending || m.isSuccess} title={m.isError ? (m.error as Error).message : undefined}
      className={clsx(cls, m.isError ? 'border-red-500/60 text-red-300' : m.isSuccess ? 'border-emerald-500/50 text-emerald-300' : 'border-amber-500/40 text-amber-200 hover:bg-amber-500/10')}>
      {m.isPending ? <Loader2 size={12} className="animate-spin" /> : m.isSuccess ? <Check size={12} /> : null}{m.isError ? 'Failed' : a.label}
    </button>
  )
}

function BulkButton({ b }: { b: { label: string; post: string; body?: unknown; hint: string } }) {
  const m = useMutation({ mutationFn: () => api(b.post, { method: 'POST', json: b.body ?? {} }) })
  return (
    <button onClick={() => m.mutate()} disabled={m.isPending || m.isSuccess} title={m.isError ? (m.error as Error).message : b.hint}
      className="rounded-lg border border-zinc-700 px-2.5 py-1 text-xs text-zinc-300 hover:border-amber-500/60 disabled:opacity-60">
      {m.isSuccess ? 'Started' : m.isError ? 'Failed' : b.label}
    </button>
  )
}

function TitleRow({ r }: { r: Row }) {
  return (
    <div className="flex gap-3 py-3">
      {r.poster_id
        ? <img src={imageUrl(r.poster_id, 120)} alt="" loading="lazy" className="h-[72px] w-12 shrink-0 rounded bg-zinc-800 object-cover" />
        : <div className="h-[72px] w-12 shrink-0 rounded bg-zinc-800/60" />}
      <div className="min-w-0 flex-1">
        {r.item_id ? <Link to={`/item/${r.item_id}`} className="text-sm font-medium hover:text-amber-400">{r.name}</Link>
          : <span className="text-sm font-medium text-zinc-300">{r.name}</span>}
        <div className="mt-1 space-y-1">
          {r.problems.map((p) => (
            <div key={p.code + (p.detail ?? '')} className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span className={clsx('inline-flex items-center gap-1.5 rounded px-1.5 py-0.5 text-xs', CHIP[p.severity])}>
                <span className={clsx('h-1.5 w-1.5 rounded-full', DOT[p.severity])} />{p.label}</span>
              {p.detail && <span className="min-w-0 max-w-xl truncate text-xs text-zinc-500" title={p.detail}>{p.detail}</span>}
              <span className="flex flex-wrap gap-1.5">{p.actions.map((a) => <ActionButton key={a.label} a={a} />)}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}

export default function Fixes() {
  const q = useQuery({ queryKey: ['inbox'], queryFn: () => api<Inbox>('/inbox'), refetchInterval: 30000 })
  const [group, setGroup] = useState<string | null>(null)
  const [text, setText] = useState('')
  const [shown, setShown] = useState(60)
  const d = q.data
  const rows = useMemo(() => (d?.rows ?? [])
    .map((r) => (group ? { ...r, problems: r.problems.filter((p) => p.group === group) } : r))
    .filter((r) => r.problems.length > 0 && (!text || r.name.toLowerCase().includes(text.toLowerCase()))), [d, group, text])

  return (
    <div className="px-8 py-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">Fixes</h1>
          <p className="text-sm text-zinc-500">What Curate couldn't sort out on its own. Fix it on the row, or open the title where it's fixed.</p>
        </div>
        <label className="flex items-center gap-2 rounded-lg border border-zinc-800 bg-zinc-900/60 px-2.5 py-1.5 text-sm">
          <Search size={14} className="text-zinc-500" />
          <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Find a title" className="w-48 bg-transparent outline-none placeholder:text-zinc-600" />
        </label>
      </div>

      <div className="mt-4"><CuratePanel /></div>

      {!d ? <p className="mt-6 text-sm text-zinc-500">Gathering…</p> : (
        <>
          <div className="mt-5 flex flex-wrap items-center gap-2">
            <button onClick={() => setGroup(null)} className={clsx('rounded-full px-3 py-1 text-sm', !group ? 'bg-amber-500/20 text-amber-300' : 'bg-zinc-800 text-zinc-400 hover:text-zinc-200')}>
              All <span className="text-xs opacity-70">{d.total}</span></button>
            {Object.entries(d.groups).filter(([g]) => d.counts[g] > 0).map(([g, label]) => (
              <button key={g} onClick={() => setGroup(group === g ? null : g)}
                className={clsx('rounded-full px-3 py-1 text-sm', group === g ? 'bg-amber-500/20 text-amber-300' : 'bg-zinc-800 text-zinc-400 hover:text-zinc-200')}>
                {label} <span className="text-xs opacity-70">{d.counts[g]}</span></button>
            ))}
          </div>
          {group && (BULK[group] || FULL[group]) && (
            <div className="mt-3 flex flex-wrap items-center gap-2">
              {(BULK[group] ?? []).map((b) => <BulkButton key={b.label} b={b} />)}
              {FULL[group] && <Link to={FULL[group]} className="ml-auto text-xs text-zinc-500 hover:text-zinc-300">Full list and tools →</Link>}
            </div>
          )}

          {rows.length === 0 ? (
            <p className="mt-8 text-sm text-zinc-500">{text || group ? 'Nothing here.' : 'Nothing needs you. Curate has it.'}</p>
          ) : (
            <div className="mt-3 divide-y divide-zinc-800/70">
              {rows.slice(0, shown).map((r) => <TitleRow key={`${r.item_id ?? r.name}`} r={r} />)}
            </div>
          )}
          {rows.length > shown && (
            <button onClick={() => setShown(shown + 100)} className="mt-3 text-sm text-zinc-400 hover:text-zinc-200">Show more ({rows.length - shown} left)</button>
          )}
        </>
      )}
    </div>
  )
}
