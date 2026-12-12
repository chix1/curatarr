import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Sparkles } from 'lucide-react'
import { api } from '../lib/api'
import type { ReviewList, ReviewProposal, TranslateCandidate } from '../lib/subs'

function titleName(p: Pick<ReviewProposal, 'kind' | 'show_title' | 'season' | 'episode' | 'title' | 'year'>) {
  return p.kind === 'episode'
    ? `${p.show_title ?? ''} · S${String(p.season).padStart(2, '0')}E${String(p.episode).padStart(2, '0')} ${p.title}`
    : `${p.title}${p.year ? ` (${p.year})` : ''}`
}

/** Clean & sync proposals that are waiting for you, with the reason the automation didn't save them. */
export function ReviewProposals() {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['subfix-review'], queryFn: () => api<ReviewList>('/subtitles/proposals') })
  const run = useMutation({
    mutationFn: () => api<{ job_id: number }>('/subtitles/autofix', { method: 'POST' }),
    onSuccess: () => setTimeout(() => qc.invalidateQueries({ queryKey: ['subfix-review'] }), 2000),
  })
  const d = q.data
  if (!d) return null
  const s = d.settings
  return (
    <div className="mt-4">
      <div className="flex flex-wrap items-center gap-3 text-xs text-zinc-500">
        <span>{d.proposals.length} to review · {d.auto_saved} saved automatically so far</span>
        <span title="Change under Settings → Subtitle tools">
          Saved on its own when at most {s.max_changed_pct}% of the lines change, at most {s.max_removed_pct}% are removed,
          and timing moves at most {s.max_offset_s} s against an embedded subtitle
        </span>
        <button onClick={() => run.mutate()} disabled={run.isPending}
          className="ml-auto flex items-center gap-1 rounded border border-amber-500/40 px-2 py-1 text-amber-200 hover:border-amber-400">
          <Sparkles size={12} />Run Clean &amp; sync now
        </button>
      </div>
      <div className="mt-3 divide-y divide-zinc-800/80 border-y border-zinc-800/80">
        {d.proposals.map((p) => (
          <Link key={p.id} to={`/item/${p.item_id}?tab=subtitles`} className="grid grid-cols-[minmax(0,16rem)_minmax(0,1fr)_auto] items-center gap-4 px-1 py-2.5 hover:bg-zinc-900/60">
            <div className="truncate text-sm text-zinc-100">{titleName(p)}</div>
            <div className="min-w-0 text-xs">
              <div className="truncate font-mono text-zinc-300">{p.ref}</div>
              <div className="truncate text-zinc-500">
                {p.fix_kind === 'translation' ? `Translation to ${(p.target_language ?? '').toUpperCase()}` : p.review ?? 'Made by hand'}
                {' · '}{p.changed} line{p.changed === 1 ? '' : 's'}{p.timing != null ? `, timing ${p.timing} s` : ''}
                {p.score_before != null && p.score_after != null ? ` · score ${p.score_before} → ${p.score_after}` : ''}
              </div>
            </div>
            <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[11px] font-semibold uppercase text-zinc-300">{p.language ?? '??'}</span>
          </Link>
        ))}
        {d.proposals.length === 0 && <p className="py-8 text-center text-sm text-zinc-500">Nothing to review.</p>}
      </div>
    </div>
  )
}

type TranslateTitle = { id: number; title: string; year: number | null; kind: string; season: number | null; episode: number | null
  show_title: string | null; candidates: TranslateCandidate[] }

/** Titles where an approved English subtitle could fill a missing or poor language. Translating is
 *  started on the title's page, one at a time. */
export function TranslateList() {
  const q = useQuery({ queryKey: ['translate-overview'], queryFn: () => api<{ titles: TranslateTitle[]; configured: boolean }>('/subtitles/translate') })
  const d = q.data
  if (!d) return null
  return (
    <div className="mt-4">
      <p className="text-xs text-zinc-500">
        {d.configured ? 'Open a title to translate it; each translation is started by hand and saved only after you check it.'
          : 'Add Lingarr under Settings → Connections to translate.'}
      </p>
      <div className="mt-3 divide-y divide-zinc-800/80 border-y border-zinc-800/80">
        {d.titles.map((t) => (
          <Link key={t.id} to={`/item/${t.id}?tab=subtitles`} className="grid grid-cols-[minmax(0,16rem)_minmax(0,1fr)] gap-4 px-1 py-2.5 hover:bg-zinc-900/60">
            <div className="truncate text-sm text-zinc-100">{titleName(t)}</div>
            <div className="min-w-0 space-y-0.5 text-xs text-zinc-400">
              {t.candidates.map((c) => (
                <div key={c.target} className="truncate">
                  <span className="mr-2 font-semibold uppercase text-zinc-500">{c.target}</span>
                  {c.why === 'missing' ? 'missing' : c.why} · from {c.source_name} ({c.source_ref}) · {c.lines} lines
                  {c.pending && <span className="ml-2 text-indigo-300">translation waiting for you</span>}
                </div>
              ))}
            </div>
          </Link>
        ))}
        {d.titles.length === 0 && <p className="py-8 text-center text-sm text-zinc-500">Nothing to translate.</p>}
      </div>
    </div>
  )
}
