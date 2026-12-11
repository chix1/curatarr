import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import clsx from 'clsx'
import { Captions, Play, Search } from 'lucide-react'
import { api } from '../lib/api'
import { ISSUE_ORDER, issueText, type SubListItem, type SubOverview } from '../lib/subs'
import { GradeBadge } from '../components/SubtitleGrade'

export default function Subtitles() {
  const [params, setParams] = useSearchParams()
  const grade = params.get('grade') ?? 'CDF'
  const issue = params.get('issue') ?? ''
  const language = params.get('lang') ?? ''
  const auto = params.get('auto') === '1'
  const [q, setQ] = useState('')
  const [limit, setLimit] = useState(100)
  const set = (patch: Record<string, string | null>) => {
    const next = new URLSearchParams(params)
    for (const [k, v] of Object.entries(patch)) (v ? next.set(k, v) : next.delete(k))
    setParams(next); setLimit(100)
  }

  const ov = useQuery({ queryKey: ['subs-overview'], queryFn: () => api<SubOverview>('/subtitles/overview') })
  const list = useQuery({
    queryKey: ['subs', grade, issue, language, auto, q, limit],
    queryFn: () => api<{ total: number; items: SubListItem[] }>(
      `/subtitles?grade=${grade}&issue=${issue}&language=${language}&q=${encodeURIComponent(q)}&limit=${limit}${auto ? '&auto=1' : ''}`),
  })
  const analyse = useMutation({ mutationFn: () => api('/subtitles/analyse', { method: 'POST' }) })

  const o = ov.data
  const g = o?.grades ?? {}
  const good = (g.A ?? 0) + (g.B ?? 0)
  const review = (g.C ?? 0) + (g.D ?? 0) + (g.F ?? 0)
  const labels = o?.labels ?? {}

  return (
    <div className="px-8 py-6">
      <div className="flex items-center gap-3">
        <Captions className="text-amber-400" size={22} />
        <h1 className="text-2xl font-semibold">Subtitles</h1>
        <button onClick={() => analyse.mutate()} disabled={analyse.isPending}
          className="ml-auto flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-sm text-zinc-200 hover:border-zinc-500">
          <Play size={14} />Analyse new and changed
        </button>
      </div>
      {o && (!o.dictionaries.sv || !o.dictionaries.en) && (
        <p className="mt-2 text-sm text-amber-400">Word lists are missing in this container; spelling and language checks are skipped.</p>
      )}

      <div className="mt-5 grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <Tile label="Good (A–B)" value={good} tone="good" active={grade === 'AB' && !auto} onClick={() => set({ grade: 'AB', auto: null, issue: null })} />
        <Tile label="Fixable automatically" value={o?.auto_fixable} active={auto} onClick={() => set({ auto: '1', grade: 'ABCDF', issue: null })} />
        <Tile label="To review (C–F)" value={review} tone="warn" active={grade === 'CDF' && !auto && !issue} onClick={() => set({ grade: null, auto: null, issue: null })} />
        {Object.entries(o?.missing ?? {}).map(([l, n]) => (
          <Tile key={l} label={`Missing ${l.toUpperCase()}`} value={n} tone={n ? 'bad' : 'good'} />
        ))}
        <Tile label="Not read yet" value={o?.files_pending} hint="files" />
      </div>

      <div className="mt-5 flex flex-wrap items-center gap-1.5">
        {['A', 'B', 'C', 'D', 'F'].map((x) => (
          <Chip key={x} active={grade.includes(x) && grade.length === 1} onClick={() => set({ grade: grade === x ? null : x, auto: null })}>
            {x} <span className="text-zinc-500">{g[x] ?? 0}</span>
          </Chip>
        ))}
        <span className="mx-1 h-4 w-px bg-zinc-800" />
        {['sv', 'en'].map((l) => (
          <Chip key={l} active={language === l} onClick={() => set({ lang: language === l ? null : l })}>{l.toUpperCase()}</Chip>
        ))}
        <span className="mx-1 h-4 w-px bg-zinc-800" />
        {ISSUE_ORDER.filter((c) => o?.issues[c]).map((c) => (
          <Chip key={c} active={issue === c} onClick={() => set({ issue: issue === c ? null : c, grade: issue === c ? null : 'ABCDF', auto: null })}>
            {labels[c] ?? c} <span className="text-zinc-500">{o?.issues[c]}</span>
          </Chip>
        ))}
        <div className="relative ml-auto">
          <Search size={14} className="absolute left-2.5 top-2 text-zinc-500" />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Title"
            className="w-56 rounded-lg border border-zinc-800 bg-zinc-900 py-1.5 pl-8 pr-3 text-sm outline-none focus:border-zinc-600" />
        </div>
      </div>

      <div className="mt-4 divide-y divide-zinc-800/80 border-y border-zinc-800/80">
        {(list.data?.items ?? []).map((s) => <Row key={s.id} s={s} labels={labels} />)}
        {list.data && list.data.items.length === 0 && <p className="py-8 text-center text-sm text-zinc-500">Nothing here.</p>}
      </div>
      {list.data && list.data.total > list.data.items.length && (
        <button onClick={() => setLimit(limit + 200)} className="mt-3 text-sm text-zinc-400 hover:text-zinc-200">
          Show more ({list.data.total - list.data.items.length} left)
        </button>
      )}
    </div>
  )
}

function Row({ s, labels }: { s: SubListItem; labels: Record<string, string> }) {
  const name = s.item_kind === 'episode'
    ? `${s.parent_title ?? ''} · S${String(s.season).padStart(2, '0')}E${String(s.episode).padStart(2, '0')} ${s.title}`
    : `${s.title}${s.year ? ` (${s.year})` : ''}`
  const shown = s.issues.filter((i) => i.severity !== 'info' || s.issues.length === 1)
  return (
    <Link to={`/item/${s.item_id}?tab=subtitles`} className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-4 px-1 py-2.5 hover:bg-zinc-900/60">
      <GradeBadge grade={s.status === 'error' ? 'F' : s.grade} after={s.grade_after} />
      <div className="min-w-0">
        <div className="truncate text-sm text-zinc-100">{name}</div>
        <div className="truncate text-xs text-zinc-500">
          {s.status === 'error' ? s.error : shown.map((i) => issueText(i, labels)).join(' · ') || 'No problems found'}
        </div>
      </div>
      <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide">
        <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-zinc-300">{s.language ?? '??'}</span>
        {s.forced && <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-zinc-400">forced</span>}
        {s.sdh && <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-zinc-400">sdh</span>}
      </div>
    </Link>
  )
}

function Tile({ label, value, tone, active, onClick, hint }:
  { label: string; value?: number; tone?: 'good' | 'warn' | 'bad'; active?: boolean; onClick?: () => void; hint?: string }) {
  const Comp = onClick ? 'button' : 'div'
  return (
    <Comp onClick={onClick} className={clsx('rounded-xl border px-4 py-3 text-left',
      active ? 'border-amber-500/50 bg-amber-500/5' : 'border-zinc-800 bg-zinc-900/60', onClick && 'hover:border-zinc-600')}>
      <div className="text-xs text-zinc-500">{label}</div>
      <div className={clsx('mt-1 text-2xl font-semibold', tone === 'good' ? 'text-emerald-300' : tone === 'warn' ? 'text-amber-300' : tone === 'bad' ? 'text-red-300' : 'text-zinc-100')}>
        {value ?? '–'}{hint && <span className="ml-1 text-xs font-normal text-zinc-500">{hint}</span>}
      </div>
    </Comp>
  )
}

function Chip({ children, active, onClick }: { children: React.ReactNode; active?: boolean; onClick?: () => void }) {
  return (
    <button onClick={onClick} className={clsx('rounded-full border px-2.5 py-1 text-xs',
      active ? 'border-amber-500/50 bg-amber-500/10 text-amber-200' : 'border-zinc-800 bg-zinc-900 text-zinc-400 hover:border-zinc-600 hover:text-zinc-200')}>
      {children}
    </button>
  )
}
