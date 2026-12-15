import { useState } from 'react'
import { Link, useSearchParams, useNavigate } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import clsx from 'clsx'
import { Captions, Play, Search } from 'lucide-react'
import { api } from '../lib/api'
import { ISSUE_ORDER, issueText, type Band, type CleanupOverview, type ReviewList, type StripOverview, type SubListItem, type SubOverview } from '../lib/subs'
import { ScorePill } from '../components/SubtitleGrade'
import { CleanupList, EmbeddedList } from '../components/SubtitleCleanup'
import { ReviewProposals, TranslateList } from '../components/SubtitleReview'

export default function Subtitles() {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const band = params.get('band') ?? 'yellow,orange,red'
  const approvedOnly = params.get('approved') === '1'
  const issue = params.get('issue') ?? ''
  const language = params.get('lang') ?? ''
  const auto = params.get('auto') === '1'
  const extras = params.get('view') === 'extras'
  const proposals = params.get('view') === 'proposals'
  const translate = params.get('view') === 'translate'
  const embeddedView = params.get('view') === 'embedded'
  const special = extras || proposals || translate || embeddedView
  const [q, setQ] = useState('')
  const [limit, setLimit] = useState(100)
  const set = (patch: Record<string, string | null>) => {
    const next = new URLSearchParams(params)
    if (!('view' in patch)) next.delete('view')
    for (const [k, v] of Object.entries(patch)) (v ? next.set(k, v) : next.delete(k))
    setParams(next); setLimit(100)
  }

  const ov = useQuery({ queryKey: ['subs-overview'], queryFn: () => api<SubOverview>('/subtitles/overview') })
  const list = useQuery({
    queryKey: ['subs', band, issue, language, auto, approvedOnly, q, limit],
    queryFn: () => api<{ total: number; items: SubListItem[] }>(
      `/subtitles?band=${band}&issue=${issue}&language=${language}&q=${encodeURIComponent(q)}&limit=${limit}${auto ? '&auto=true' : ''}${approvedOnly ? '&approved=true' : ''}`),
  })
  const reviewQ = useQuery({ queryKey: ['subfix-review'], queryFn: () => api<ReviewList>('/subtitles/proposals') })
  const trans = useQuery({ queryKey: ['translate-overview'], queryFn: () => api<{ titles: unknown[] }>('/subtitles/translate') })
  const strip = useQuery({ queryKey: ['strip-overview'], queryFn: () => api<StripOverview>('/subtitles/embedded-strip') })
  const clean = useQuery({ queryKey: ['subclean-overview'], queryFn: () => api<CleanupOverview>('/subtitles/cleanup') })
  const analyse = useMutation({ mutationFn: () => api('/subtitles/analyse', { method: 'POST' }) })

  const o = ov.data
  const g = o?.bands ?? ({} as Record<Band, number>)
  const review = (g.yellow ?? 0) + (g.orange ?? 0) + (g.red ?? 0)
  const ALL = 'green,yellow,orange,red'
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

      <div className="mt-5 grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-6">
        <Tile label="Good (90+)" value={g.green} tone="good" active={band === 'green' && !auto && !approvedOnly && !special} onClick={() => set({ band: 'green', auto: null, issue: null, approved: null })} />
        <Tile label="Fixable automatically" value={o?.auto_fixable} active={auto && !special} onClick={() => set({ auto: '1', band: ALL, issue: null, approved: null })} />
        <Tile label="To review (below 90)" value={review} tone="warn" active={band === 'yellow,orange,red' && !auto && !issue && !approvedOnly && !special} onClick={() => set({ band: null, auto: null, issue: null, approved: null })} />
        <Tile label="Approved" value={o?.approved} tone="good" active={approvedOnly && !special} onClick={() => set({ approved: '1', band: ALL, auto: null, issue: null })} />
        {Object.entries(o?.missing ?? {}).map(([l, n]) => (
          <Tile key={l} label={`Missing ${l.toUpperCase()}`} value={n} tone={n ? 'bad' : 'good'}
            onClick={n ? () => navigate(`/fixes/details?sub=missing&lang=${l}`) : undefined} />
        ))}
        <Tile label="Proposals to review" value={reviewQ.data?.proposals.length} tone={reviewQ.data?.proposals.length ? 'warn' : 'good'}
          hint={reviewQ.data?.auto_saved ? `${reviewQ.data.auto_saved} auto-saved` : undefined}
          active={proposals} onClick={() => set({ view: proposals ? null : 'proposals' })} />
        <Tile label="Can be translated" value={trans.data?.titles.length} active={translate}
          onClick={() => set({ view: translate ? null : 'translate' })} />
        <Tile label="Extra files to remove" value={clean.data?.ready} hint={clean.data?.waiting ? `+${clean.data.waiting} waiting` : undefined}
          tone={clean.data?.ready ? 'warn' : 'good'} active={extras} onClick={() => set({ view: extras ? null : 'extras' })} />
        <Tile label="Embedded to remove" value={strip.data?.ready_files} tone={strip.data?.ready_files ? 'warn' : 'good'}
          hint="files" active={embeddedView} onClick={() => set({ view: embeddedView ? null : 'embedded' })} />
        <Tile label="Not read yet" value={(o?.files_pending ?? 0) + (o?.embedded_unread ?? 0)} hint="files / embedded" />
      </div>

      {extras ? <CleanupList /> : proposals ? <ReviewProposals /> : translate ? <TranslateList /> : embeddedView ? <EmbeddedList /> : (<>
      <div className="mt-5 flex flex-wrap items-center gap-1.5">
        {([['green', '90+'], ['yellow', '75–89'], ['orange', '50–74'], ['red', 'below 50']] as [Band, string][]).map(([b, label]) => (
          <Chip key={b} active={band === b} onClick={() => set({ band: band === b ? null : b, auto: null, approved: null })}>
            <span className={`mr-1 inline-block h-2 w-2 rounded-full ${b === 'green' ? 'bg-emerald-400' : b === 'yellow' ? 'bg-yellow-400' : b === 'orange' ? 'bg-orange-400' : 'bg-red-400'}`} />
            {label} <span className="text-zinc-500">{g[b] ?? 0}</span>
          </Chip>
        ))}
        <span className="mx-1 h-4 w-px bg-zinc-800" />
        {['sv', 'en'].map((l) => (
          <Chip key={l} active={language === l} onClick={() => set({ lang: language === l ? null : l })}>{l.toUpperCase()}</Chip>
        ))}
        <span className="mx-1 h-4 w-px bg-zinc-800" />
        {ISSUE_ORDER.filter((c) => o?.issues[c]).map((c) => (
          <Chip key={c} active={issue === c} onClick={() => set({ issue: issue === c ? null : c, band: issue === c ? null : ALL, auto: null, approved: null })}>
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
      </>)}
    </div>
  )
}

function Row({ s, labels }: { s: SubListItem; labels: Record<string, string> }) {
  const name = s.item_kind === 'episode'
    ? `${s.parent_title ?? ''} · S${String(s.season).padStart(2, '0')}E${String(s.episode).padStart(2, '0')} ${s.title}`
    : `${s.title}${s.year ? ` (${s.year})` : ''}`
  const shown = s.issues.filter((i) => i.severity !== 'info')
  return (
    <Link to={`/item/${s.item_id}?tab=subtitles`} className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-4 px-1 py-2.5 hover:bg-zinc-900/60">
      <ScorePill score={s.status === 'ok' ? s.score : null} after={s.score_after} />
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
        {s.kind === 'embedded' && <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-zinc-400">embedded</span>}
        {s.approved_at && <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-emerald-300">approved</span>}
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
