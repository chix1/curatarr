import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, ArrowDown, ArrowUp, Check, Clock, Download, ExternalLink, Search, X } from 'lucide-react'
import clsx from 'clsx'
import { api, formatBytes, timeAgo } from '../lib/api'
import { Badge } from './Badges'

type Format = { name: string; score: number }
type FileInfo = { path?: string; size?: number; date_added?: string; quality?: string; score?: number | null; formats: Format[]
  release_group?: string; scene_name?: string; edition?: string; languages?: string[]; media_info?: Record<string, any>; quality_cutoff_not_met?: boolean }
type Profile = { name: string; upgrade_allowed: boolean; cutoff_quality?: string; cutoff_score?: number; min_score?: number; min_upgrade_score?: number }
type Current = { season?: number | null; arr: string; arr_name: string; arr_url: string; kind: string; title: string; slug?: string; monitored?: boolean
  profile?: Profile; file?: FileInfo | null; seasons?: { season: number; episodes: number; files: number; min_score?: number | null; max_score?: number | null; qualities: Record<string, number> }[]
  history: { date: string; event: string; source_title: string; quality?: string; score?: number; indexer?: string; client?: string }[]
  queue: { title: string; status: string; state: string; size: number; left: number; eta?: string; quality?: string; messages: string[] }[] }
type Release = { guid: string; indexer: string; title: string; protocol: string; size: number; age: string; age_hours?: number
  seeders?: number; leechers?: number; quality: string; proper: boolean; score: number | null; formats: Format[]
  approved: boolean; rejected: boolean; temporarily_rejected?: boolean; rejections: string[]; languages: string[]
  release_group?: string; edition?: string; flags?: string[] | number; info_url?: string; full_season?: boolean; episodes?: number[]
  quality_weight?: number; score_delta: number | null; quality_delta: number | null; size_delta: number | null }

const SORTS = { score: 'Score', quality: 'Quality', size: 'Size', age: 'Age', peers: 'Peers' } as const

function FormatChips({ formats }: { formats: Format[] }) {
  if (!formats?.length) return <span className="text-xs text-zinc-500">No custom formats</span>
  return (
    <span className="flex flex-wrap gap-1">
      {formats.map((f) => (
        <span key={f.name} className={clsx('rounded px-1.5 py-0.5 text-[11px] font-medium ring-1 ring-inset',
          f.score > 0 ? 'bg-emerald-500/10 text-emerald-300 ring-emerald-500/25' : f.score < 0 ? 'bg-red-500/10 text-red-300 ring-red-500/25' : 'bg-zinc-800 text-zinc-300 ring-zinc-700')}>
          {f.name} <span className="opacity-70">{f.score > 0 ? '+' : ''}{f.score}</span>
        </span>
      ))}
    </span>
  )
}

function Delta({ v, unit = '', invert = false }: { v: number | null | undefined; unit?: string; invert?: boolean }) {
  if (v == null || v === 0) return null
  const good = invert ? v < 0 : v > 0
  return <span className={clsx('ml-1 inline-flex items-center text-xs', good ? 'text-emerald-400' : 'text-red-400')}>
    {v > 0 ? <ArrowUp size={11} /> : <ArrowDown size={11} />}{unit ? unit : Math.abs(v)}</span>
}

export function ScoreBar({ score, cutoff }: { score?: number | null; cutoff?: number | null }) {
  if (score == null) return <span className="text-zinc-500">–</span>
  const pct = cutoff ? Math.max(0, Math.min(100, (score / cutoff) * 100)) : 100
  return (
    <div className="flex items-center gap-3">
      <span className={clsx('text-2xl font-semibold tabular-nums', score < 0 ? 'text-red-300' : cutoff && score >= cutoff ? 'text-emerald-300' : 'text-amber-300')}>{score}</span>
      {cutoff != null && (
        <div className="flex-1">
          <div className="h-1.5 overflow-hidden rounded bg-zinc-800"><div className={clsx('h-full', score >= cutoff ? 'bg-emerald-500' : 'bg-amber-500')} style={{ width: `${pct}%` }} /></div>
          <div className="mt-1 text-xs text-zinc-500">{score >= cutoff ? 'Cutoff reached' : `${cutoff - score} below cutoff ${cutoff}`}</div>
        </div>
      )}
    </div>
  )
}

type BetterInfo = { mode: 'on' | 'off' | null; general: boolean; locked: boolean; checked_at?: string | null
  seasons: { season: number; mode: 'on' | 'off' | null; episodes: number; locked: number }[] }

function ModePicker({ mode, inherited, onPick, disabled }: { mode: string | null; inherited: string; onPick: (m: string | null) => void; disabled?: boolean }) {
  const opts: [string | null, string, string][] = [
    [null, `As set (${inherited})`, 'Follows the setting above'],
    ['on', 'Always', 'Looked for at night even with the general search off'],
    ['off', 'Never', 'Never looked for; any proposal is removed'],
  ]
  return (
    <div className={clsx('flex overflow-hidden rounded-lg border border-zinc-700', disabled && 'opacity-40')}>
      {opts.map(([m, label, hint]) => (
        <button key={label} title={hint} disabled={disabled} onClick={() => onPick(m)}
          className={clsx('px-2.5 py-1', mode === m ? 'bg-amber-500/20 text-amber-300' : 'hover:bg-zinc-800')}>{label}</button>
      ))}
    </div>
  )
}

function BetterToggle({ itemId }: { itemId: number }) {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['item', itemId, 'better'], queryFn: () => api<BetterInfo>(`/items/${itemId}/better`) })
  const save = useMutation({ mutationFn: (v: { mode: string | null; season?: number }) => api(`/items/${itemId}/better`, { method: 'PUT', json: v }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['item', itemId, 'better'] }); qc.invalidateQueries({ queryKey: ['inbox'] }) } })
  if (!q.data) return null
  const d = q.data
  const top = d.mode ?? (d.general ? 'on' : 'off')
  return (
    <div className="space-y-2 text-xs text-zinc-400"
      title="Curate looks for a clearly better release at night for titles with a poor file, and proposes it under Fixes. Nothing is grabbed on its own, and nothing locked as final is ever looked for.">
      <div className="flex flex-wrap items-center gap-2">
        Look for better releases
        {d.locked ? <span className="rounded bg-emerald-500/15 px-2 py-1 text-emerald-300">Locked as final: never upgraded</span>
          : <ModePicker mode={d.mode} inherited={d.general ? 'on' : 'off'} onPick={(m) => save.mutate({ mode: m })} />}
        {d.checked_at && <span className="text-zinc-500">last looked {timeAgo(d.checked_at)}</span>}
      </div>
      {d.seasons.length > 0 && (
        <div className="flex flex-wrap gap-x-5 gap-y-2 pl-1">
          {d.seasons.map((s) => (
            <div key={s.season} className="flex items-center gap-2">
              <span className="w-16 text-zinc-500">{s.season === 0 ? 'Specials' : `Season ${s.season}`}</span>
              {s.locked >= s.episodes ? <span className="text-emerald-300/80">locked as final</span> : (
                <>
                  <ModePicker mode={s.mode} inherited={top} onPick={(m) => save.mutate({ mode: m, season: s.season })} />
                  {s.locked > 0 && <span className="text-emerald-300/80" title="Locked episodes are never upgraded, and no season pack is used for this season">{s.locked} locked</span>}
                </>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

type ShrinkInfo = { mode: 'on' | 'off' | null; general: boolean; season_modes: Record<string, 'on' | 'off'>
  files: { file_id: number; name: string; status: string; note?: string | null; old_size?: number; new_size?: number; quality?: { metric: string; mean: number; bar?: number } | null; can_undo: boolean }[] }

function ShrinkToggle({ itemId, seasons }: { itemId: number; seasons: number[] }) {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['item', itemId, 'shrink'], queryFn: () => api<ShrinkInfo>(`/items/${itemId}/shrink`) })
  const done = () => { qc.invalidateQueries({ queryKey: ['item', itemId, 'shrink'] }); qc.invalidateQueries({ queryKey: ['inbox'] }) }
  const save = useMutation({ mutationFn: (v: { mode: string | null; season?: number }) => api(`/items/${itemId}/shrink`, { method: 'PUT', json: v }), onSuccess: done })
  const act = useMutation({ mutationFn: (v: { id: number; action: string }) => api(`/shrink/${v.id}/${v.action}`, { method: 'POST' }), onSuccess: done })
  const testNow = useMutation({ mutationFn: () => api(`/items/${itemId}/shrink/test`, { method: 'POST' }) })
  if (!q.data) return null
  const d = q.data
  const top = d.mode ?? (d.general ? 'on' : 'off')
  const STATUS: Record<string, string> = { tested: 'proposed', approved: 'shrinks tonight', encoding: 'encoding', done: 'shrunk', failed: 'failed',
    unsuitable: 'not worth it', undone: 'undone' }
  return (
    <div className="space-y-2 text-xs text-zinc-400" title="AV1 re-encode of the picture at night, after a sample test; audio, subtitles and chapters untouched">
      <div className="flex flex-wrap items-center gap-2">
        Shrink to AV1
        <ModePicker mode={d.mode} inherited={d.general ? 'on' : 'off'} onPick={(m) => save.mutate({ mode: m })} />
        <button onClick={() => testNow.mutate()} disabled={testNow.isPending || testNow.isSuccess}
          title="ab-av1 searches the best setting on samples now, outside the night window. Nothing is changed: a proposal shows up here and under Fixes."
          className="rounded-lg border border-zinc-700 px-2.5 py-1 hover:border-amber-500/60">{testNow.isSuccess ? 'Testing – see Activity' : 'Test now'}</button>
        {testNow.isError && <span className="text-red-300">{(testNow.error as Error).message}</span>}
      </div>
      {seasons.length > 0 && (
        <div className="flex flex-wrap gap-x-5 gap-y-2 pl-1">
          {seasons.map((s) => (
            <div key={s} className="flex items-center gap-2">
              <span className="w-16 text-zinc-500">{s === 0 ? 'Specials' : `Season ${s}`}</span>
              <ModePicker mode={d.season_modes[String(s)] ?? null} inherited={top} onPick={(m) => save.mutate({ mode: m, season: s })} />
            </div>
          ))}
        </div>
      )}
      {d.files.map((f) => (
        <div key={f.file_id} className="flex flex-wrap items-center gap-2 pl-1">
          <span className="text-zinc-300">{f.name}</span>
          <span className="rounded bg-zinc-800 px-1.5 py-0.5">{STATUS[f.status] ?? f.status}</span>
          {f.old_size && f.new_size ? <span>{formatBytes(f.old_size)} → {f.status === 'done' ? '' : 'about '}{formatBytes(f.new_size)}</span> : null}
          {f.quality && <span>{f.quality.metric} {f.quality.mean}</span>}
          {f.note && <span className="text-zinc-500">{f.note}</span>}
          {f.status === 'tested' && <button onClick={() => act.mutate({ id: f.file_id, action: 'approve' })} className="rounded border border-amber-500/40 px-2 py-0.5 text-amber-200">Shrink tonight</button>}
          {['tested', 'approved', 'failed'].includes(f.status) && <button onClick={() => act.mutate({ id: f.file_id, action: 'now' })}
            title="Encode it now, outside the night window, at the lowest priority" className="rounded border border-amber-500/40 px-2 py-0.5 text-amber-200">Shrink now</button>}
          {f.status === 'approved' && <button onClick={() => act.mutate({ id: f.file_id, action: 'cancel' })} className="rounded border border-zinc-700 px-2 py-0.5">Cancel</button>}
          {f.can_undo && <button onClick={() => act.mutate({ id: f.file_id, action: 'undo' })} className="rounded border border-zinc-700 px-2 py-0.5 hover:border-red-500/60">Undo (put the original back)</button>}
        </div>
      ))}
    </div>
  )
}

export default function Replace({ itemId, kind }: { itemId: number; kind: string }) {
  const cur = useQuery({ queryKey: ['item', itemId, 'replace'], queryFn: () => api<Current>(`/items/${itemId}/replace`), retry: false })
  const [search, setSearch] = useState<{ season?: number } | null>(null)

  if (cur.isLoading) return <p className="text-sm text-zinc-500">Asking Radarr/Sonarr…</p>
  if (cur.error) return <p className="text-sm text-red-300">{(cur.error as Error).message}</p>
  const c = cur.data!
  const arrName = c.arr === 'radarr' ? 'Radarr' : 'Sonarr'
  const link = c.slug ? `${c.arr_url}/${c.arr === 'radarr' ? 'movie' : 'series'}/${c.slug}` : c.arr_url

  return (
    <div className="space-y-6">
      {kind !== 'episode' && <BetterToggle itemId={itemId} />}
      {kind !== 'episode' && <ShrinkToggle itemId={itemId} seasons={(c.seasons ?? []).map((x: { season: number }) => x.season)} />}
      <div className="grid gap-4 xl:grid-cols-[1fr_22rem]">
        <section className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-zinc-200">Current file in {c.arr_name}</h3>
            <a href={link} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-xs text-zinc-400 hover:text-amber-400">Open in {arrName}<ExternalLink size={12} /></a>
          </div>
          {c.file ? (
            <div className="mt-3 space-y-3">
              <ScoreBar score={c.file.score} cutoff={c.profile?.cutoff_score} />
              <FormatChips formats={c.file.formats} />
              <dl className="grid grid-cols-[8rem_1fr] gap-x-4 gap-y-1 text-sm">
                <dt className="text-zinc-500">Quality</dt><dd>{c.file.quality}{c.file.quality_cutoff_not_met && <span className="ml-2 text-xs text-amber-300">below quality cutoff</span>}</dd>
                <dt className="text-zinc-500">Release</dt><dd className="break-all">{c.file.scene_name ?? '–'}</dd>
                <dt className="text-zinc-500">Group</dt><dd>{c.file.release_group ?? '–'}</dd>
                <dt className="text-zinc-500">Size</dt><dd>{formatBytes(c.file.size)}</dd>
                {c.file.languages?.length ? <><dt className="text-zinc-500">Languages</dt><dd>{c.file.languages.join(', ')}</dd></> : null}
                <dt className="text-zinc-500">Added</dt><dd>{c.file.date_added ? new Date(c.file.date_added).toLocaleDateString() : '–'}</dd>
                {c.file.media_info && Object.keys(c.file.media_info).length > 0 && <><dt className="text-zinc-500">{arrName} sees</dt>
                  <dd className="text-zinc-300">{Object.values(c.file.media_info).filter((v) => typeof v !== 'object').join(' · ')}</dd></>}
              </dl>
            </div>
          ) : c.seasons ? (
            <table className="mt-3 w-full text-sm">
              <thead className="text-left text-xs uppercase tracking-wide text-zinc-500"><tr><th className="pb-1.5">Season</th><th>Files</th><th>Quality</th><th>Score</th><th /></tr></thead>
              <tbody className="divide-y divide-zinc-800/70">
                {c.seasons.map((s) => (
                  <tr key={s.season}>
                    <td className="py-2">{s.season === 0 ? 'Specials' : `Season ${s.season}`}</td>
                    <td>{s.files}/{s.episodes}</td>
                    <td className="text-zinc-400">{Object.entries(s.qualities).map(([q, n]) => `${q} ×${n}`).join(', ') || '–'}</td>
                    <td className={clsx('tabular-nums', s.min_score != null && c.profile?.cutoff_score != null && s.min_score < c.profile.cutoff_score ? 'text-amber-300' : 'text-zinc-200')}>
                      {s.min_score == null ? '–' : s.min_score === s.max_score ? s.min_score : `${s.min_score}–${s.max_score}`}</td>
                    <td className="text-right"><button onClick={() => setSearch({ season: s.season })} className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 px-2.5 py-1 text-xs hover:border-amber-500/60"><Search size={12} />Search season</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <p className="mt-3 text-sm text-zinc-500">{arrName} has no file for this.</p>}
        </section>

        <section className="space-y-4">
          {c.profile && (
            <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 text-sm">
              <h3 className="mb-2 font-semibold text-zinc-200">Profile · {c.profile.name}</h3>
              <dl className="grid grid-cols-[8rem_1fr] gap-y-1">
                <dt className="text-zinc-500">Cutoff quality</dt><dd>{c.profile.cutoff_quality ?? '–'}</dd>
                <dt className="text-zinc-500">Cutoff score</dt><dd>{c.profile.cutoff_score ?? '–'}</dd>
                <dt className="text-zinc-500">Minimum score</dt><dd>{c.profile.min_score ?? '–'}</dd>
                <dt className="text-zinc-500">Upgrades</dt><dd>{c.profile.upgrade_allowed ? 'Allowed' : 'Off'}</dd>
                <dt className="text-zinc-500">Monitored</dt><dd>{c.monitored ? 'Yes' : 'No'}</dd>
              </dl>
            </div>
          )}
          {c.queue.length > 0 && (
            <div className="rounded-xl border border-sky-500/30 bg-sky-500/5 p-4 text-sm">
              <h3 className="mb-2 flex items-center gap-2 font-semibold text-sky-300"><Download size={15} />Downloading</h3>
              {c.queue.map((q) => (
                <div key={q.title} className="mb-2">
                  <div className="break-all text-zinc-200">{q.title}</div>
                  <div className="mt-1 h-1.5 overflow-hidden rounded bg-zinc-800"><div className="h-full bg-sky-500" style={{ width: `${q.size ? 100 * (1 - q.left / q.size) : 0}%` }} /></div>
                  <div className="mt-1 text-xs text-zinc-400">{q.status}{q.eta ? ` · ${q.eta} left` : ''}{q.messages[0] ? ` · ${q.messages[0]}` : ''}</div>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>

      {c.history.length > 0 && (
        <section className="rounded-xl border border-zinc-800 bg-zinc-900/30 px-4 py-2 text-sm">
          <h3 className="py-1 font-semibold text-zinc-300">History in {arrName}</h3>
          <ul className="divide-y divide-zinc-800/70">
            {c.history.map((h, i) => (
              <li key={i} className="flex flex-wrap gap-x-3 py-1.5">
                <span className="w-24 shrink-0 text-xs text-zinc-500">{timeAgo(h.date)}</span>
                <span className="w-40 shrink-0 text-xs uppercase tracking-wide text-zinc-400">{h.event.replace(/([A-Z])/g, ' $1').toLowerCase()}</span>
                <span className="min-w-0 flex-1 break-all text-zinc-300">{h.source_title}</span>
                <span className="text-xs text-zinc-500">{[h.quality, h.score != null ? `score ${h.score}` : null, h.indexer].filter(Boolean).join(' · ')}</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {kind !== 'show' && !search && (
        <div className="flex flex-wrap items-center gap-3">
          <button onClick={() => setSearch({})} className="inline-flex items-center gap-2 rounded-lg bg-amber-500 px-4 py-2 text-sm font-medium text-zinc-950 hover:bg-amber-400">
            <Search size={16} />{kind === 'episode' ? 'Search this episode' : 'Interactive search'}
          </button>
          {kind === 'episode' && c.season != null && (
            <>
              <button onClick={() => setSearch({ season: c.season! })} className="inline-flex items-center gap-2 rounded-lg border border-zinc-700 px-4 py-2 text-sm hover:border-amber-500/60">
                <Search size={16} />Search whole season {c.season}
              </button>
              <span className="text-xs text-zinc-500">Season packs: Sonarr imports the episodes where the pack is an upgrade or the file is missing.</span>
            </>
          )}
        </div>
      )}
      {search && <Results itemId={itemId} season={search.season} arrName={arrName} cutoff={c.profile?.cutoff_score} onClose={() => setSearch(null)} />}
    </div>
  )
}

function Results({ itemId, season, arrName, cutoff, onClose }: { itemId: number; season?: number; arrName: string; cutoff?: number; onClose: () => void }) {
  const q = useQuery({
    queryKey: ['releases', itemId, season ?? null],
    queryFn: () => api<{ releases: Release[] }>(`/items/${itemId}/releases${season != null ? `?season=${season}` : ''}`),
    retry: false, staleTime: 10 * 60_000,
  })
  const [sort, setSort] = useState<keyof typeof SORTS>('score')
  const [hideRejected, setHideRejected] = useState(false)
  const [confirm, setConfirm] = useState<Release | null>(null)
  const grab = useMutation({ mutationFn: (r: Release) => api(`/items/${itemId}/releases/grab`, { method: 'POST', json: { guid: r.guid } }), onSuccess: () => setConfirm(null) })

  const rows = useMemo(() => {
    const list = [...(q.data?.releases ?? [])].filter((r) => !hideRejected || !r.rejected)
    const key: Record<string, (r: Release) => number> = {
      score: (r) => r.score ?? -1e9, quality: (r) => r.quality_weight ?? 0, size: (r) => r.size,
      age: (r) => -(r.age_hours ?? 0), peers: (r) => r.seeders ?? -1,
    }
    return list.sort((a, b) => key[sort](b) - key[sort](a) || (b.score ?? 0) - (a.score ?? 0))
  }, [q.data, sort, hideRejected])

  return (
    <section className="rounded-xl border border-zinc-800 bg-zinc-900/40">
      <div className="flex flex-wrap items-center gap-3 border-b border-zinc-800 px-4 py-3">
        <h3 className="font-semibold">Interactive search{season != null ? ` · season ${season}` : ''}</h3>
        {q.data && <span className="text-sm text-zinc-500">{q.data.releases.length} releases · {q.data.releases.filter((r) => r.approved).length} accepted by the profile</span>}
        <div className="ml-auto flex items-center gap-3 text-sm">
          <label className="flex items-center gap-1.5 text-zinc-400"><input type="checkbox" checked={hideRejected} onChange={(e) => setHideRejected(e.target.checked)} className="accent-amber-500" />Hide rejected</label>
          <select value={sort} onChange={(e) => setSort(e.target.value as keyof typeof SORTS)} className="rounded-lg border border-zinc-700 bg-zinc-950 px-2 py-1 text-sm">
            {Object.entries(SORTS).map(([k, v]) => <option key={k} value={k}>Sort: {v}</option>)}
          </select>
          <button onClick={() => q.refetch()} className="text-zinc-400 hover:text-zinc-100">Search again</button>
          <button onClick={onClose} className="text-zinc-400 hover:text-zinc-100"><X size={16} /></button>
        </div>
      </div>
      {q.isFetching && <p className="px-4 py-6 text-sm text-zinc-400">{arrName} is searching the indexers… this can take a minute.</p>}
      {q.error && <p className="px-4 py-6 text-sm text-red-300">{(q.error as Error).message}</p>}
      {!q.isFetching && q.data && (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="bg-zinc-900 text-left text-xs uppercase tracking-wide text-zinc-500">
              <tr>{['Source', 'Age', 'Release', 'Size', 'Peers', 'Quality', 'Score', ''].map((h) => <th key={h} className="px-3 py-2 font-medium">{h}</th>)}</tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/70">
              {rows.map((r) => (
                <tr key={r.guid} className={clsx('align-top', r.rejected && !r.temporarily_rejected && 'opacity-70')}>
                  <td className="px-3 py-2.5"><Badge tone={r.protocol === 'torrent' ? 'info' : 'accent'}>{r.protocol}</Badge><div className="mt-1 text-xs text-zinc-400">{r.indexer}</div></td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-zinc-400">{r.age}</td>
                  <td className="min-w-[24rem] px-3 py-2.5">
                    <div className="break-all text-zinc-200">
                      {r.info_url ? <a href={r.info_url} target="_blank" rel="noreferrer" className="hover:text-amber-400">{r.title}</a> : r.title}
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-1.5">
                      <FormatChips formats={r.formats} />
                      {r.languages.map((l) => <Badge key={l}>{l}</Badge>)}
                      {Array.isArray(r.flags) && r.flags.map((f) => <Badge key={f} tone="good">{f}</Badge>)}
                      {r.full_season && <Badge>Season pack</Badge>}
                    </div>
                    {r.rejections.length > 0 && (
                      <ul className={clsx('mt-1.5 space-y-0.5 text-xs', r.temporarily_rejected ? 'text-amber-300' : 'text-red-300')}>
                        {r.rejections.map((x) => <li key={x} className="flex gap-1.5"><AlertTriangle size={12} className="mt-0.5 shrink-0" />{x}</li>)}
                      </ul>
                    )}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5">{formatBytes(r.size)}{r.size_delta != null && <div className="text-xs text-zinc-500">{r.size_delta > 0 ? '+' : '−'}{formatBytes(Math.abs(r.size_delta))}</div>}</td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-zinc-400">{r.protocol === 'torrent' ? `${r.seeders ?? '?'} / ${r.leechers ?? '?'}` : '–'}</td>
                  <td className="whitespace-nowrap px-3 py-2.5">{r.quality}{r.proper && <Badge tone="good" className="ml-1">Proper</Badge>}<Delta v={r.quality_delta} /></td>
                  <td className="whitespace-nowrap px-3 py-2.5 tabular-nums">
                    <span className={clsx('font-semibold', (r.score ?? 0) < 0 ? 'text-red-300' : cutoff != null && (r.score ?? 0) >= cutoff ? 'text-emerald-300' : 'text-zinc-200')}>{r.score ?? '–'}</span>
                    {r.score_delta != null && r.score_delta !== 0 && <div className={clsx('text-xs', r.score_delta > 0 ? 'text-emerald-400' : 'text-red-400')}>{r.score_delta > 0 ? '+' : ''}{r.score_delta}</div>}
                  </td>
                  <td className="px-3 py-2.5 text-right">
                    <button onClick={() => setConfirm(r)} title="Grab this release"
                      className={clsx('inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-xs font-medium',
                        r.approved ? 'bg-amber-500 text-zinc-950 hover:bg-amber-400' : 'border border-zinc-600 text-zinc-300 hover:border-amber-500/60')}>
                      {r.approved ? <Check size={12} /> : r.temporarily_rejected ? <Clock size={12} /> : <AlertTriangle size={12} />}Grab
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {rows.length === 0 && <p className="px-4 py-6 text-sm text-zinc-500">No releases.</p>}
        </div>
      )}

      {confirm && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-6" onClick={() => setConfirm(null)}>
          <div className="w-full max-w-xl rounded-2xl border border-zinc-700 bg-zinc-900 p-5" onClick={(e) => e.stopPropagation()}>
            <h3 className="text-lg font-semibold">Replace with this release?</h3>
            <p className="mt-2 break-all text-sm text-zinc-300">{confirm.title}</p>
            <p className="mt-2 text-sm text-zinc-400">{confirm.quality} · score {confirm.score ?? '–'}{confirm.score_delta != null ? ` (${confirm.score_delta > 0 ? '+' : ''}${confirm.score_delta} vs current)` : ''} · {formatBytes(confirm.size)}</p>
            {confirm.rejections.length > 0 && (
              <div className="mt-3 rounded-lg border border-red-500/30 bg-red-500/5 p-3 text-sm text-red-200">
                <div className="mb-1 font-medium">{arrName} would not pick this on its own:</div>
                <ul className="list-disc pl-5">{confirm.rejections.map((x) => <li key={x}>{x}</li>)}</ul>
              </div>
            )}
            <p className="mt-3 text-xs text-zinc-500">{arrName} downloads it and replaces the file on import. Curatarr follows the download and refreshes the title in Plex.</p>
            <div className="mt-4 flex gap-2">
              <button onClick={() => grab.mutate(confirm)} disabled={grab.isPending} className="rounded-lg bg-amber-500 px-3 py-1.5 text-sm font-medium text-zinc-950 hover:bg-amber-400">{grab.isPending ? 'Sending…' : 'Grab'}</button>
              <button onClick={() => setConfirm(null)} className="rounded-lg px-3 py-1.5 text-sm text-zinc-400 hover:text-zinc-100">Cancel</button>
              {grab.isError && <span className="self-center text-sm text-red-300">{(grab.error as Error).message}</span>}
            </div>
          </div>
        </div>
      )}
    </section>
  )
}
