import { useState, type ReactNode } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import { ChevronLeft, ExternalLink, FlaskConical, Layers, RefreshCcw, Wand2 } from 'lucide-react'
import clsx from 'clsx'
import {
  api, formatBytes, imageUrl, resolution,
  type Activity, type Episode, type Item, type MediaFile,
} from '../lib/api'
import { Badge, LangChips } from '../components/Badges'
import ActivityList from '../components/ActivityList'
import MetadataEditor from '../components/MetadataEditor'
import FixMatch from '../components/FixMatch'
import MediaInfo from '../components/MediaInfo'
import Replace from '../components/Replace'
import Posters from '../components/Posters'
import GoalView, { GoalDots, STATE, type GoalRow, type GoalState } from '../components/Goal'
import SubtitleTracks from '../components/SubtitleTracks'
import { FinalButton, FinalSeriesButton } from '../components/FinalLock'

type Tab = 'status' | 'overview' | 'files' | 'subtitles' | 'episodes' | 'replace' | 'posters' | 'activity'

export default function Detail() {
  const id = Number(useParams().id)
  const { data: item, error } = useQuery({ queryKey: ['item', id], queryFn: () => api<Item>(`/items/${id}`) })
  const [params] = useSearchParams()
  const [tab, setTab] = useState<Tab | null>((params.get('tab') as Tab) || null)
  const [fixing, setFixing] = useState(false)
  const scan = useMutation({ mutationFn: () => api(`/items/${id}/scan`, { method: 'POST' }) })
  const mux = useMutation({ mutationFn: () => api(`/items/${id}/muxarr`, { method: 'POST' }) })
  const conns = useQuery({ queryKey: ['connections'], queryFn: () => api<{ kind: string }[]>('/connections') })
  const hasMuxarr = (conns.data ?? []).some((c) => c.kind === 'muxarr')
  const hasPosterizarr = (conns.data ?? []).some((c) => c.kind === 'posterizarr')

  if (error) return <div className="p-8 text-red-300">{String(error.message)}</div>
  if (!item) return <div className="p-8 text-zinc-500">Loading…</div>

  const isShow = item.kind === 'show'
  const current: Tab = tab ?? (isShow ? 'episodes' : 'status')
  const file = item.files[0]
  const tabs: [Tab, string][] = (isShow
    ? [['episodes', `Episodes (${item.episodes?.length ?? 0})`], ['overview', 'Metadata'], ['subtitles', 'Subtitles'], ['replace', 'Replace'], ['posters', 'Posters'], ['activity', 'Activity']]
    : [['status', 'Status'], ['overview', 'Metadata'], ['files', `Media info${item.files.length > 1 ? ` (${item.files.length} files)` : ''}`], ['subtitles', 'Subtitles'], ['replace', 'Replace'], ['posters', 'Posters'], ['activity', 'Activity']]
  ).filter(([t]) => t !== 'posters' || hasPosterizarr) as [Tab, string][]
  const backTo = item.parent ? `/item/${item.parent.id}` : isShow ? '/series' : '/movies'
  const hasArt = !!(item.plex_art || item.parent)

  return (
    <div>
      <div className="relative z-20 border-b border-zinc-800">
        <div className="absolute inset-0 overflow-hidden">
          {hasArt && item.plex_art && (
            <img src={imageUrl(item.id, 1280, 'art')} alt="" className="absolute inset-0 h-full w-full object-cover opacity-25 blur-sm" />
          )}
          <div className="absolute inset-0 bg-gradient-to-t from-zinc-950 via-zinc-950/80 to-zinc-950/40" />
        </div>
        <div className="relative flex gap-8 px-8 pb-6 pt-5">
          <div className="w-44 shrink-0">
            <Link to={backTo} className="mb-4 inline-flex items-center gap-1 text-sm text-zinc-400 hover:text-zinc-100">
              <ChevronLeft size={16} />{item.parent ? item.parent.title : 'Back'}
            </Link>
            {item.plex_thumb && (
              <img src={imageUrl(item.id, 400)} alt="" className={clsx('w-44 rounded-xl ring-1 ring-zinc-700 shadow-2xl', item.kind === 'episode' && 'aspect-video object-cover')} />
            )}
          </div>
          <div className="min-w-0 flex-1 pt-9">
            <h1 className="text-3xl font-semibold tracking-tight">
              {item.kind === 'episode' && <span className="text-zinc-400">S{String(item.season).padStart(2, '0')}E{String(item.episode).padStart(2, '0')} · </span>}
              {item.title} {item.year && <span className="font-normal text-zinc-400">({item.year})</span>}
            </h1>
            <MetaLine item={item} />
            <div className="mt-4 flex flex-wrap items-center gap-2">
              <StatusChips item={item} file={file} />
            </div>
            <div className="mt-4 flex flex-wrap items-center gap-3 text-sm">
              <IdLinks item={item} />
              {item.kind !== 'episode' && (
                <button onClick={() => setFixing(true)}
                  className="ml-auto inline-flex items-center gap-2 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-sm text-zinc-200 hover:border-zinc-500">
                  <Wand2 size={14} />Fix match
                </button>
              )}
              {hasMuxarr && (
                <button onClick={() => mux.mutate()} disabled={mux.isPending} title={mux.error ? (mux.error as Error).message : 'Let Muxarr clean up tracks and metadata for this title'}
                  className={clsx('inline-flex items-center gap-2 rounded-lg border bg-zinc-900 px-3 py-1.5 text-sm hover:border-zinc-500', mux.isError ? 'border-red-500/60 text-red-300' : 'border-zinc-700 text-zinc-200')}>
                  <Layers size={14} />{mux.isSuccess ? 'Sent to Muxarr' : 'Run Muxarr'}
                </button>
              )}
              {item.kind !== 'show' && (
                <Link to={`/lab?item=${item.id}`} title="Play from Plex with Curatarr's subtitle on top"
                  className="inline-flex items-center gap-2 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-sm text-zinc-200 hover:border-zinc-500">
                  <FlaskConical size={14} />Play in lab
                </Link>
              )}
              {item.kind === 'show' ? <FinalSeriesButton item={item} /> : <FinalButton item={item} />}
              <button onClick={() => scan.mutate()} disabled={scan.isPending}
                className=" inline-flex items-center gap-2 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-sm text-zinc-200 hover:border-zinc-500">
                <RefreshCcw size={14} className={clsx(scan.isPending && 'animate-spin')} />Rescan files
              </button>
            </div>
          </div>
        </div>
        <div className="relative flex gap-1 px-8">
          {tabs.map(([t, label]) => (
            <button key={t} onClick={() => setTab(t)} className={clsx(
              'border-b-2 px-4 py-2.5 text-sm font-medium transition',
              current === t ? 'border-amber-500 text-amber-400' : 'border-transparent text-zinc-400 hover:text-zinc-100')}>
              {label}
            </button>
          ))}
        </div>
      </div>

      {fixing && <FixMatch itemId={item.id} title={item.title} onClose={() => setFixing(false)} />}
      <div className="px-8 py-6">
        {current === 'status' && <GoalView itemId={item.id} />}
        {current === 'overview' && <Overview item={item} />}
        {current === 'files' && item.files.map((f) => <MediaInfo key={f.id} file={f} languages={item.languages} itemId={item.id} />)}
        {current === 'episodes' && <Episodes showId={item.id} episodes={item.episodes ?? []} languages={item.languages} />}
        {current === 'subtitles' && <SubtitleTracks itemId={item.id} kind={item.kind} languages={item.languages} subLangs={file?.sub_langs} />}
        {current === 'replace' && <Replace itemId={item.id} kind={item.kind} />}
        {current === 'posters' && <Posters itemId={item.id} posterId={item.parent?.id ?? item.id} />}
        {current === 'activity' && <ItemActivity id={item.id} />}
      </div>
    </div>
  )
}

function MetaLine({ item }: { item: Item }) {
  const m = item.meta ?? {}
  const parts = [
    m.content_rating, m.duration_ms ? `${Math.round(m.duration_ms / 60000)} min` : null,
    (m.genres ?? []).slice(0, 3).join(', ') || null, m.studio,
  ].filter(Boolean)
  return <p className="mt-1 text-sm text-zinc-400">{parts.join(' · ')}</p>
}

function StatusChips({ item, file }: { item: Item; file?: MediaFile }) {
  const v = file?.video
  return (
    <>
      <Badge tone={item.plex_matched ? 'good' : 'bad'}>{item.plex_matched ? 'Plex matched' : 'Plex unmatched'}</Badge>
      {item.kind !== 'episode' && (item.arr_id
        ? <Badge tone={item.arr_monitored ? 'neutral' : 'info'}>{item.kind === 'movie' ? 'Radarr' : 'Sonarr'} · {item.arr_monitored ? 'monitored' : 'unmonitored'}</Badge>
        : <Badge tone="warn">Not in {item.kind === 'movie' ? 'Radarr' : 'Sonarr'}</Badge>)}
      {item.arr_quality && <Badge>{item.arr_quality}</Badge>}
      {(item as any).arr_cf_score != null && <Badge tone={(item as any).arr_cf_score < 0 ? 'bad' : (item as any).arr_cf_cutoff != null && (item as any).arr_cf_score < (item as any).arr_cf_cutoff ? 'warn' : 'good'}
        title={(item as any).arr_cf_cutoff != null ? `Cutoff ${(item as any).arr_cf_cutoff}` : undefined}>CF {(item as any).arr_cf_score}</Badge>}
      {v && <Badge>{(v as any).resolution ?? resolution(v)}</Badge>}
      {v?.codec && <Badge tone={v.codec === 'av1' ? 'accent' : 'neutral'}>{(v as any).codec_name ?? v.codec}</Badge>}
      {(v as any)?.dynamic_range && (v as any).dynamic_range !== 'SDR' && <Badge tone="warn">{(v as any).dynamic_range}</Badge>}
      {(file?.audio as any)?.[0] && <Badge>{[...(file!.audio as any[])].sort((a, b) => (a.default ? -1 : 0) - (b.default ? -1 : 0))[0].format}</Badge>}
      {file && file.probe_status === 'ok' && <span className="ml-1 flex items-center gap-1.5 text-xs text-zinc-500">Subtitles <LangChips wanted={item.languages} have={file.sub_langs} /></span>}
      {file && file.probe_status === 'missing' && <Badge tone="bad" title={file.probe_error}>File not reachable</Badge>}
      {file && file.probe_status === 'error' && <Badge tone="bad" title={file.probe_error}>Scan failed</Badge>}
    </>
  )
}

function IdLinks({ item }: { item: Item }) {
  const links: [string, string][] = []
  const tmdbType = item.kind === 'movie' ? 'movie' : 'tv'
  if (item.tmdb_id) links.push(['TMDB', `https://www.themoviedb.org/${tmdbType}/${item.tmdb_id}`])
  if (item.imdb_id) links.push(['IMDb', `https://www.imdb.com/title/${item.imdb_id}`])
  if (item.tvdb_id) links.push(['TVDB', `https://thetvdb.com/dereferrer/series/${item.tvdb_id}`])
  if (item.kind === 'movie' && item.tmdb_id && item.links.radarr) links.push(['Radarr', `${item.links.radarr}/movie/${item.tmdb_id}`])
  return (
    <>
      {links.map(([label, href]) => (
        <a key={label} href={href} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-zinc-400 hover:text-amber-400">
          {label}<ExternalLink size={12} />
        </a>
      ))}
    </>
  )
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[10rem_1fr] gap-4 py-2 text-sm">
      <dt className="text-zinc-500">{label}</dt>
      <dd className="min-w-0 break-words text-zinc-200">{children ?? <span className="text-zinc-600">–</span>}</dd>
    </div>
  )
}

function Overview({ item }: { item: Item }) {
  return (
    <div className="grid gap-8 lg:grid-cols-[1fr_24rem]">
      <div>
        <div className="mt-6"><MetadataEditor itemId={item.id} /></div>
      </div>
      <dl className="h-fit divide-y divide-zinc-800/70 rounded-xl border border-zinc-800 bg-zinc-900/50 px-4">
        <Field label="Plex key">{item.plex_key}</Field>
        <Field label="Plex agent">{item.plex_guid}</Field>
        <Field label="TMDB">{item.tmdb_id}</Field>
        <Field label="IMDb">{item.imdb_id}</Field>
        <Field label="TVDB">{item.tvdb_id}</Field>
        {item.kind !== 'episode' && <Field label={item.kind === 'movie' ? 'Radarr path' : 'Sonarr path'}>{item.arr_path}</Field>}
      </dl>
    </div>
  )
}

function Table({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  return (
    <div className="overflow-x-auto rounded-xl border border-zinc-800">
      <table className="w-full text-sm">
        <thead className="bg-zinc-900 text-left text-xs uppercase tracking-wide text-zinc-500">
          <tr>{head.map((h) => <th key={h} className="px-3 py-2 font-medium">{h}</th>)}</tr>
        </thead>
        <tbody className="divide-y divide-zinc-800/70">
          {rows.map((r, i) => <tr key={i} className="hover:bg-zinc-900/60">{r.map((c, j) => <td key={j} className="px-3 py-2 text-zinc-300">{c}</td>)}</tr>)}
        </tbody>
      </table>
    </div>
  )
}

function Episodes({ showId, episodes, languages }: { showId: number; episodes: Episode[]; languages: string[] }) {
  const goals = useQuery({ queryKey: ['goal', 'show', showId], queryFn: () => api<Record<string, { state: GoalState; next: string | null; rows: GoalRow[] }>>(`/items/${showId}/goals`) })
  const seasons = [...new Set(episodes.map((e) => e.season))]
  return (
    <div className="space-y-8">
      {seasons.map((s) => (
        <section key={s}>
          <h3 className="mb-2 text-sm font-semibold text-zinc-300">{s === 0 ? 'Specials' : `Season ${s}`}</h3>
          <Table head={['Ep', 'Title', 'Status', 'Video', 'Audio', 'Subtitles', 'Size']} rows={episodes.filter((e) => e.season === s).map((e) => [
            <span className="tabular-nums text-zinc-500">{e.episode}</span>,
            <span className="flex items-center gap-2"><Link to={`/item/${e.id}`} className="hover:text-amber-400">{e.title}</Link>
              {e.final_state && <Badge tone={e.final_state === 'changed' ? 'warn' : 'good'}>{e.final_state === 'changed' ? 'Final · changed' : 'Final'}</Badge>}</span>,
            goals.data?.[e.id] ? <span title={goals.data[e.id].next ?? undefined}>{goals.data[e.id].state === 'done' ? <span className="text-xs text-emerald-300">{STATE.done.label}</span> : <GoalDots rows={goals.data[e.id].rows} />}</span> : <span className="text-xs text-zinc-600">Not looked at yet</span>,
            e.probe_status === 'ok' ? <span className="flex gap-1">{e.video?.resolution && <Badge>{e.video.resolution}</Badge>}<Badge tone={e.video?.codec_name === 'AV1' ? 'accent' : 'neutral'}>{e.video?.codec_name ?? e.video?.codec}</Badge>{e.video?.dynamic_range && e.video.dynamic_range !== 'SDR' && <Badge tone="warn">{e.video.dynamic_range}</Badge>}</span>
              : <Badge tone="bad">{e.probe_status === 'missing' ? 'No access' : e.probe_status ?? 'Not scanned'}</Badge>,
            (e.audio ?? []).map((a: any) => `${a.language ?? '?'}${a.format ? ` ${a.format}` : ''}`).join(', '),
            e.probe_status === 'ok' ? <LangChips wanted={languages} have={e.sub_langs} /> : null,
            <span className="tabular-nums">{formatBytes(e.size)}</span>,
          ])} />
        </section>
      ))}
    </div>
  )
}

function ItemActivity({ id }: { id: number }) {
  const { data } = useQuery({ queryKey: ['activity', id], queryFn: () => api<Activity[]>(`/activity?item_id=${id}&limit=200`) })
  return <ActivityList rows={data ?? []} showItemLinks={false} />
}
