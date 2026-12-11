import { Link } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import clsx from 'clsx'
import { Play, RefreshCcw } from 'lucide-react'
import { api } from '../lib/api'
import { ISSUE_ORDER, fmtTime, issueText, type SubOverview, type SubTrack } from '../lib/subs'
import { GradeBadge } from './SubtitleGrade'

const sevTone: Record<string, string> = {
  high: 'text-red-300', medium: 'text-amber-300', low: 'text-zinc-300', info: 'text-zinc-400',
}

export default function SubtitleTracks({ itemId }: { itemId: number }) {
  const tracks = useQuery({ queryKey: ['item-subs', itemId], queryFn: () => api<SubTrack[]>(`/items/${itemId}/subtitles`) })
  const ov = useQuery({ queryKey: ['subs-overview'], queryFn: () => api<SubOverview>('/subtitles/overview') })
  const again = useMutation({ mutationFn: () => api<{ job_id: number }>(`/items/${itemId}/subtitles/analyse`, { method: 'POST' }) })
  const last = useQuery({
    queryKey: ['subs-activity', itemId],
    queryFn: () => api<{ message: string; ts?: string; created_at?: string; level?: string }[]>(`/activity?item_id=${itemId}&source=subtitles&limit=1`),
  })
  const jobsQ = useQuery({ queryKey: ['jobs'], queryFn: () => api<{ id: number; status: string }[]>('/jobs') })
  const jobList = jobsQ.data ?? []
  const running = again.isPending || (!!again.data && jobList.some((j) => j.id === again.data!.job_id && ['queued', 'running', 'paused'].includes(j.status)))
  const labels = ov.data?.labels ?? {}
  const list = tracks.data ?? []
  const external = list.filter((t) => t.kind === 'external')
  const embedded = list.filter((t) => t.kind === 'embedded')

  return (
    <div className="max-w-5xl space-y-4">
      <div className="flex items-center gap-3">
        <span className="text-sm text-zinc-500">{external.length} external · {embedded.length} embedded</span>
        {again.isError && <span className="text-xs text-red-400">{(again.error as Error).message}</span>}
        {last.data?.[0] && <span className="text-xs text-zinc-500">{last.data[0].message}</span>}
        <button onClick={() => again.mutate()} disabled={running}
          className="ml-auto flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-sm text-zinc-200 hover:border-zinc-500">
          <RefreshCcw size={14} className={clsx(running && 'animate-spin')} />{running ? 'Analysing…' : 'Analyse again'}
        </button>
      </div>
      {list.length === 0 && !tracks.isLoading && (
        <p className="text-sm text-zinc-500">Not analysed yet. "Analyse again" reads the subtitles next to this file.</p>
      )}
      {external.map((t) => <Track key={t.id} t={t} labels={labels} itemId={itemId} />)}
      {embedded.length > 0 && (
        <div className="rounded-xl border border-zinc-800 bg-zinc-900/40 p-4">
          <div className="text-sm font-medium text-zinc-300">Embedded</div>
          <div className="mt-2 flex flex-wrap gap-2">
            {embedded.map((t) => (
              <span key={t.id} className="rounded-md bg-zinc-800 px-2 py-1 text-xs text-zinc-300">
                {(t.language ?? '??').toUpperCase()} {t.format ?? ''}{t.forced ? ' · forced' : ''}{t.sdh ? ' · SDH' : ''}
                <span className="ml-1 text-zinc-500">{t.status === 'image' ? 'image, not read' : 'not read'}</span>
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

function Track({ t, labels, itemId }: { t: SubTrack; labels: Record<string, string>; itemId: number }) {
  const m = t.metrics
  const issues = [...t.issues].sort((a, b) => ISSUE_ORDER.indexOf(a.code) - ISSUE_ORDER.indexOf(b.code))
  const lab = (at?: number | null) => `/lab?item=${t.item_id}&sub=${encodeURIComponent(`${t.media_file_id}:${t.ref}`)}${at != null ? `&t=${Math.max(0, Math.floor(at - 3))}` : ''}`
  return (
    <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
      <div className="flex items-start gap-4">
        <GradeBadge grade={t.status === 'error' ? 'F' : t.grade} after={t.grade_after} />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="truncate font-medium text-zinc-100">{t.ref}</span>
            <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[11px] font-semibold uppercase text-zinc-300">{t.language ?? '??'}</span>
            {t.forced && <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[11px] uppercase text-zinc-400">forced</span>}
            {t.sdh && <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[11px] uppercase text-zinc-400">sdh</span>}
          </div>
          <div className="mt-1 text-xs text-zinc-500">
            {t.status === 'error' ? t.error : [
              m.cues != null && `${m.cues} lines`, m.words != null && `${m.words} words`,
              m.unknown_pct != null && `${m.unknown_pct}% unknown words`, t.encoding,
              m.last != null && `last line ${fmtTime(m.last as number)}`,
            ].filter(Boolean).join(' · ')}
          </div>
        </div>
        {itemId === t.item_id && (
          <Link to={lab()} className="flex items-center gap-1.5 rounded-lg border border-zinc-700 px-2.5 py-1 text-xs text-zinc-300 hover:border-zinc-500">
            <Play size={12} />Check sync
          </Link>
        )}
      </div>
      {issues.length > 0 && (
        <div className="mt-3 space-y-2 border-t border-zinc-800 pt-3">
          {issues.map((i) => (
            <div key={i.code} className="text-sm">
              <div className={clsx('flex items-center gap-2', sevTone[i.severity])}>
                {issueText(i, labels)}
                {i.auto && <span className="rounded bg-emerald-500/10 px-1.5 text-[10px] font-semibold uppercase text-emerald-300">auto-fixable</span>}
              </div>
              {i.words && i.words.length > 0 && <div className="mt-0.5 text-xs text-zinc-500">{i.words.slice(0, 10).join(', ')}</div>}
              {i.examples.length > 0 && (
                <div className="mt-1 space-y-0.5">
                  {i.examples.map((e, k) => (
                    <div key={k} className="flex gap-3 text-xs">
                      {e.t != null
                        ? <Link to={lab(e.t)} className="w-16 shrink-0 font-mono text-zinc-500 hover:text-amber-300">{fmtTime(e.t)}</Link>
                        : <span className="w-16 shrink-0" />}
                      <span className="truncate text-zinc-400">{e.text}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
