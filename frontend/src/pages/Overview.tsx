import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import clsx from 'clsx'
import { Check, Search } from 'lucide-react'
import { api, imageUrl } from '../lib/api'
import { CuratePanel } from '../components/CuratePanel'
import { GoalDots, STATE, type GoalRow, type GoalState } from '../components/Goal'

type Ov = { total: number; seen: number; states: Record<GoalState, number>; parts: { key: string; label: string; ok: number }[] }
type Title = { id: number; poster_id: number; name: string; rows: GoalRow[]; next: string | null }
const ORDER: GoalState[] = ['ready', 'needs_you', 'working', 'done']
const HINT: Record<GoalState, string> = {
  ready: 'Both subtitles are in place. Look at them if you like, then approve: the video is then rewritten once, without the tracks inside it.',
  needs_you: 'Something Curatarr can\'t settle on its own. Open the title to see what.',
  working: 'Curatarr continues with these by itself.',
  done: 'MKV, the right audio, one English and one Swedish file, nothing left inside.',
}

export default function Overview() {
  const qc = useQueryClient()
  const [params, setParams] = useSearchParams()
  const ov = useQuery({ queryKey: ['goals'], queryFn: () => api<Ov>('/goals'), refetchInterval: 20000 })
  const o = ov.data
  const first = ORDER.find((s) => (o?.states[s] ?? 0) > 0) ?? 'working'
  const state = (params.get('show') as GoalState) || first
  const [text, setText] = useState('')
  const [limit, setLimit] = useState(60)
  const [picked, setPicked] = useState<Set<number>>(new Set())
  const list = useQuery({
    queryKey: ['goals', state, text, limit], enabled: !!o,
    queryFn: () => api<{ total: number; items: Title[] }>(`/goals/${state}?limit=${limit}&q=${encodeURIComponent(text)}`),
  })
  const approve = useMutation({
    mutationFn: (ids: number[]) => api('/goals/approve', { method: 'POST', json: { item_ids: ids } }),
    onSuccess: () => { setPicked(new Set()); qc.invalidateQueries({ queryKey: ['goals'] }) },
  })
  const items = list.data?.items ?? []
  const doubt = (t: Title) => t.rows.some((r) => r.warn)
  const pct = o && o.total ? Math.round((100 * o.states.done) / o.total) : 0

  return (
    <div className="px-8 py-6">
      <h1 className="text-2xl font-semibold">Overview</h1>
      {o && (
        <div className="mt-4 grid gap-8 lg:grid-cols-[14rem_1fr]">
          <div>
            <div className="text-4xl font-semibold tabular-nums text-emerald-300">{o.states.done}</div>
            <div className="text-sm text-zinc-400">of {o.total} movies and episodes done ({pct} %)</div>
            {o.seen < o.total && <div className="mt-1 text-xs text-zinc-500">{o.total - o.seen} not looked at yet</div>}
          </div>
          <div className="space-y-2">
            {o.parts.map((p) => (
              <div key={p.key} className="grid grid-cols-[10rem_1fr_6rem] items-center gap-3 text-sm">
                <span className="text-zinc-300">{p.label}</span>
                <div className="h-2 overflow-hidden rounded-full bg-zinc-800"><div className="h-full bg-emerald-500/80" style={{ width: `${(100 * p.ok) / Math.max(1, o.total)}%` }} /></div>
                <span className="text-right tabular-nums text-zinc-500">{p.ok} of {o.total}</span>
              </div>
            ))}
          </div>
        </div>
      )}
      <div className="mt-6"><CuratePanel /></div>

      <div className="mt-6 flex flex-wrap items-center gap-2">
        {ORDER.map((s) => (
          <button key={s} onClick={() => { setParams({ show: s }); setLimit(60); setPicked(new Set()) }}
            className={clsx('inline-flex items-center gap-2 rounded-full px-3 py-1 text-sm', state === s ? 'bg-amber-500/20 text-amber-300' : 'bg-zinc-800 text-zinc-400 hover:text-zinc-200')}>
            <span className={clsx('h-2 w-2 rounded-full', STATE[s].dot)} />{STATE[s].label} <span className="text-xs opacity-70">{o?.states[s] ?? 0}</span>
          </button>
        ))}
        <label className="ml-auto flex items-center gap-2 rounded-lg border border-zinc-800 bg-zinc-900/60 px-2.5 py-1.5 text-sm">
          <Search size={14} className="text-zinc-500" />
          <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Find a title" className="w-48 bg-transparent outline-none placeholder:text-zinc-600" />
        </label>
      </div>
      <div className="mt-2 flex min-h-8 flex-wrap items-center gap-3">
        <p className="text-sm text-zinc-500">{HINT[state]}</p>
        {state === 'ready' && items.length > 0 && (
          <span className="ml-auto flex gap-2 text-sm">
            <button onClick={() => setPicked(picked.size ? new Set() : new Set(items.filter((t) => !doubt(t)).map((t) => t.id)))}
              className="rounded-lg border border-zinc-700 px-2.5 py-1 text-zinc-300 hover:border-zinc-500">{picked.size ? 'Clear' : 'Pick all without remarks'}</button>
            <button onClick={() => approve.mutate([...picked])} disabled={!picked.size || approve.isPending}
              className="inline-flex items-center gap-1 rounded-lg bg-amber-500 px-3 py-1 font-medium text-zinc-950 hover:bg-amber-400 disabled:opacity-40"><Check size={14} />Approve {picked.size || ''}</button>
          </span>
        )}
      </div>

      <div className="mt-2 divide-y divide-zinc-800/70">
        {items.map((t) => (
          <div key={t.id} className="flex items-center gap-4 py-2.5">
            {state === 'ready' && (
              <input type="checkbox" checked={picked.has(t.id)} aria-label={`Pick ${t.name}`} className="h-4 w-4 accent-amber-500"
                onChange={() => { const n = new Set(picked); if (n.has(t.id)) n.delete(t.id); else n.add(t.id); setPicked(n) }} />
            )}
            <img src={imageUrl(t.poster_id, 120)} alt="" loading="lazy" className="h-16 w-11 shrink-0 rounded bg-zinc-800 object-cover" />
            <div className="min-w-0 flex-1">
              <Link to={`/item/${t.id}`} className="text-sm font-medium hover:text-amber-400">{t.name}</Link>
              <div className="mt-1"><GoalDots rows={t.rows} /></div>
              {state !== 'done' && <div className={clsx('mt-1 truncate text-xs', doubt(t) || state === 'needs_you' ? 'text-amber-200/90' : 'text-zinc-500')}
                title={t.next ?? undefined}>{t.rows.filter((r) => r.warn).map((r) => `${r.label}: ${r.warn}`).join(' · ') || (state === 'ready' ? 'Both passed every check' : t.next)}</div>}
            </div>
          </div>
        ))}
        {list.data && !items.length && <p className="py-8 text-sm text-zinc-500">{text ? 'No title by that name here.' : 'Nothing here.'}</p>}
      </div>
      {list.data && list.data.total > items.length && (
        <button onClick={() => setLimit(limit + 200)} className="mt-3 text-sm text-zinc-400 hover:text-zinc-200">Show more ({list.data.total - items.length} left)</button>
      )}
    </div>
  )
}
