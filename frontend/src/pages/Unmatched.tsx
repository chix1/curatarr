import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import { EyeOff, ExternalLink, RotateCcw, RefreshCcw, Folder, CheckCircle2, Wand2, Search } from 'lucide-react'
import clsx from 'clsx'
import { api, imageUrl } from '../lib/api'
import { Badge } from '../components/Badges'
import FixMatch from '../components/FixMatch'

type Side = { id?: number; key?: string; title?: string; year?: number; tmdb?: string; imdb?: string; tvdb?: string
  thumb?: boolean; matched?: boolean; files?: string[] | number; folders?: string[]; slug?: string; path?: string; file?: string; monitored?: number }
type Finding = { key: string; category: string; title?: string; year?: number; plex: Side | null; arr: Side | null
  arr_name?: string; arr_kind?: string; arr_url?: string; reason: string; ignored: boolean }
type Category = { id: string; severity: 'error' | 'warning' | 'info'; label: string; count: number }
type Result = { categories: Category[]; findings: Finding[]; ignored: number; machine_id?: string; plex_url?: string }

const sevDot = { error: 'bg-red-500', warning: 'bg-amber-500', info: 'bg-sky-500' }

export default function Unmatched() {
  const [params, setParams] = useSearchParams()
  const kind = (params.get('kind') as 'movie' | 'show') ?? 'movie'
  const [showIgnored, setShowIgnored] = useState(false)
  const { data, isLoading } = useQuery({
    queryKey: ['items', 'unmatched', kind, showIgnored],
    queryFn: () => api<Result>(`/unmatched?kind=${kind}&ignored=${showIgnored}`),
  })
  const active = params.get('c') ?? data?.categories.find((c) => c.count)?.id ?? 'wrong_match'
  const rows = (data?.findings ?? []).filter((f) => f.category === active)
  const total = data?.categories.reduce((n, c) => n + c.count, 0) ?? 0
  const fixAll = useMutation({ mutationFn: () => api(`/unmatched/fix-wrong?kind=${kind}`, { method: 'POST' }) })
  const set = (patch: Record<string, string | null>) => {
    const next = new URLSearchParams(params)
    for (const [k, v] of Object.entries(patch)) v ? next.set(k, v) : next.delete(k)
    setParams(next, { replace: true })
  }

  return (
    <div className="px-8 py-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Unmatched</h1>
          <p className="text-sm text-zinc-500">Plex compared with {kind === 'movie' ? 'Radarr' : 'Sonarr'} and the disk, by id and by file.</p>
        </div>
        <div className="flex items-center gap-3">
          <label className="flex items-center gap-2 text-sm text-zinc-400">
            <input type="checkbox" checked={showIgnored} onChange={(e) => setShowIgnored(e.target.checked)} className="accent-amber-500" />
            Show ignored{data?.ignored ? ` (${data.ignored})` : ''}
          </label>
          <div className="flex gap-1 rounded-lg border border-zinc-800 bg-zinc-900 p-1">
            {(['movie', 'show'] as const).map((k) => (
              <button key={k} onClick={() => set({ kind: k, c: null })} className={clsx('rounded-md px-3 py-1 text-sm font-medium',
                kind === k ? 'bg-zinc-700 text-zinc-100' : 'text-zinc-400 hover:text-zinc-200')}>{k === 'movie' ? 'Movies' : 'Series'}</button>
            ))}
          </div>
        </div>
      </div>

      <div className="mt-5 grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
        {(data?.categories ?? []).map((c) => (
          <button key={c.id} onClick={() => set({ c: c.id })} className={clsx(
            'rounded-xl border p-3 text-left transition',
            active === c.id ? 'border-amber-500/60 bg-amber-500/10' : 'border-zinc-800 bg-zinc-900/50 hover:border-zinc-600',
            c.count === 0 && active !== c.id && 'opacity-50')}>
            <div className="flex items-center gap-2 text-2xl font-semibold tabular-nums">
              <span className={clsx('h-2 w-2 rounded-full', c.count ? sevDot[c.severity] : 'bg-zinc-600')} />{c.count}
            </div>
            <div className="mt-1 text-xs leading-snug text-zinc-400">{c.label}</div>
          </button>
        ))}
      </div>

      <div className="mt-6 space-y-3">
        {isLoading && <p className="text-zinc-500">Comparing…</p>}
        {!isLoading && total === 0 && (
          <div className="flex items-center gap-2 text-emerald-400"><CheckCircle2 size={18} />Everything matches.</div>
        )}
        {!isLoading && total > 0 && rows.length === 0 && <p className="text-sm text-zinc-500">Nothing in this category.</p>}
        {active === 'wrong_match' && rows.some((f) => !f.ignored && f.plex && f.arr) && (
          <div className="flex flex-wrap items-center gap-3 rounded-xl border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-sm">
            <span className="text-zinc-300">Match every one of these in Plex to the title {kind === 'movie' ? 'Radarr' : 'Sonarr'} has (by its {kind === 'movie' ? 'TMDB/IMDb' : 'TVDB'} id).
              Only sure matches are made; the rest are listed in Activity.</span>
            <button onClick={() => fixAll.mutate()} disabled={fixAll.isPending || fixAll.isSuccess}
              className="ml-auto rounded-lg bg-amber-500 px-3 py-1.5 text-sm font-medium text-zinc-950 hover:bg-amber-400 disabled:opacity-60">
              {fixAll.isSuccess ? 'Started – see Activity' : `Match all ${rows.filter((f) => !f.ignored && f.plex && f.arr).length} to ${kind === 'movie' ? 'Radarr' : 'Sonarr'}`}
            </button>
          </div>
        )}
        {rows.map((f) => <Row key={f.key} f={f} data={data!} kind={kind} />)}
      </div>
    </div>
  )
}

function Row({ f, data, kind }: { f: Finding; data: Result; kind: 'movie' | 'show' }) {
  const ignore = useMutation({ mutationFn: () => api('/unmatched/ignore', { method: 'POST', json: { key: f.key, ignored: !f.ignored, title: f.title } }) })
  const refresh = useMutation({ mutationFn: () => api(`/items/${f.plex!.id}/plex-refresh`, { method: 'POST' }) })
  const [fixing, setFixing] = useState(false)
  const toArr = useMutation({
    mutationFn: () => api<{ name: string; year?: number }>(`/items/${f.plex!.id}/match-arr`, { method: 'POST',
      json: { tmdb: f.arr!.tmdb, imdb: f.arr!.imdb, tvdb: f.arr!.tvdb, title: f.arr!.title, year: f.arr!.year } }),
  })
  const arrName = f.arr_kind === 'sonarr' || kind === 'show' ? 'Sonarr' : 'Radarr'
  const idKey = kind === 'movie' ? 'tmdb' : 'tvdb'
  const conflict = !!(f.plex?.[idKey] && f.arr?.[idKey] && f.plex[idKey] !== f.arr[idKey])
  const plexLink = f.plex && data.plex_url && data.machine_id
    ? `${data.plex_url}/web/index.html#!/server/${data.machine_id}/details?key=${encodeURIComponent(`/library/metadata/${f.plex.key}`)}` : null
  const arrLink = f.arr?.slug && f.arr_url ? `${f.arr_url}/${f.arr_kind === 'radarr' ? 'movie' : 'series'}/${f.arr.slug}` : null

  return (
    <div className={clsx('flex gap-4 rounded-xl border border-zinc-800 bg-zinc-900/50 p-3', f.ignored && 'opacity-50')}>
      <div className="h-24 w-16 shrink-0 overflow-hidden rounded-md bg-zinc-800">
        {f.plex?.thumb ? <img src={imageUrl(f.plex.id!, 120)} alt="" loading="lazy" className="h-full w-full object-cover" />
          : <div className="flex h-full items-center justify-center text-zinc-600"><Folder size={20} /></div>}
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline gap-2">
          {f.plex ? <Link to={`/item/${f.plex.id}`} className="font-medium hover:text-amber-400">{f.title}</Link> : <span className="font-medium">{f.title}</span>}
          {f.year && <span className="text-sm text-zinc-500">{f.year}</span>}
        </div>
        <p className="mt-0.5 text-sm text-zinc-400">{f.reason}</p>
        <div className="mt-2 grid gap-2 text-xs md:grid-cols-2">
          <SideBox label="Plex" side={f.plex} idKey={idKey} conflict={conflict} />
          <SideBox label={f.arr_name ?? (kind === 'movie' ? 'Radarr' : 'Sonarr')} side={f.arr} idKey={idKey} conflict={conflict} isArr />
        </div>
      </div>
      <div className="flex shrink-0 flex-col items-end gap-1.5 text-sm">
        {plexLink && <a href={plexLink} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-zinc-300 hover:text-amber-400">Open in Plex<ExternalLink size={13} /></a>}
        {arrLink && <a href={arrLink} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-zinc-300 hover:text-amber-400">Open in {f.arr_kind === 'radarr' ? 'Radarr' : 'Sonarr'}<ExternalLink size={13} /></a>}
        {f.plex && f.arr && ['wrong_match', 'plex_unmatched', 'merged'].includes(f.category) && (
          toArr.isSuccess ? <span className="text-xs text-emerald-300">Matched to {toArr.data?.name} {toArr.data?.year ?? ''}</span>
            : <button onClick={() => toArr.mutate()} disabled={toArr.isPending} title={`Match it in Plex to the title ${arrName} has, by its id`}
              className="inline-flex items-center gap-1 font-medium text-amber-400 hover:text-amber-300">
              <Wand2 size={13} className={clsx(toArr.isPending && 'animate-pulse')} />Match to {arrName}
            </button>
        )}
        {toArr.isError && <span className="max-w-[16rem] text-right text-xs text-red-300">{(toArr.error as Error).message}</span>}
        {f.plex && ['wrong_match', 'plex_unmatched', 'merged', 'duplicate'].includes(f.category) && (
          <button onClick={() => setFixing(true)} className="inline-flex items-center gap-1 text-zinc-400 hover:text-zinc-100">
            <Search size={13} />{f.arr ? 'Search…' : 'Fix match'}
          </button>
        )}
        {fixing && f.plex && <FixMatch itemId={f.plex.id!} title={f.plex.title ?? ''} onClose={() => setFixing(false)} />}
        {f.plex && (
          <button onClick={() => refresh.mutate()} disabled={refresh.isPending} className="inline-flex items-center gap-1 text-zinc-400 hover:text-zinc-100">
            <RefreshCcw size={13} className={clsx(refresh.isPending && 'animate-spin')} />{refresh.isSuccess ? 'Refresh sent' : 'Refresh in Plex'}
          </button>
        )}
        <button onClick={() => ignore.mutate()} className="mt-auto inline-flex items-center gap-1 text-zinc-500 hover:text-zinc-200">
          {f.ignored ? <><RotateCcw size={13} />Restore</> : <><EyeOff size={13} />Ignore</>}
        </button>
      </div>
    </div>
  )
}

function SideBox({ label, side, idKey, conflict, isArr }: { label: string; side: Side | null; idKey: 'tmdb' | 'tvdb'; conflict: boolean; isArr?: boolean }) {
  if (!side) return (
    <div className="rounded-lg border border-dashed border-zinc-700 px-3 py-2 text-zinc-500">
      <span className="font-semibold uppercase tracking-wide">{label}</span> · not found
    </div>
  )
  const ids: [string, string | undefined][] = [['TMDB', side.tmdb], ['IMDb', side.imdb], ['TVDB', side.tvdb]]
  const where = isArr ? (side.file || side.path) : (Array.isArray(side.files) ? side.files[0] : undefined)
  return (
    <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 px-3 py-2">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="font-semibold uppercase tracking-wide text-zinc-400">{label}</span>
        <span className="text-zinc-200">{side.title}{side.year ? ` (${side.year})` : ''}</span>
        {side.matched === false && <Badge tone="bad">no match</Badge>}
        {isArr && side.monitored === 0 && <Badge tone="info">unmonitored</Badge>}
      </div>
      <div className="mt-1 flex flex-wrap gap-1.5">
        {ids.filter(([, v]) => v).map(([k, v]) => (
          <Badge key={k} tone={conflict && k.toLowerCase() === idKey ? 'bad' : 'neutral'}>{k} {v}</Badge>
        ))}
      </div>
      {where && <div className="mt-1 truncate font-mono text-[11px] text-zinc-500" title={where}>{where}</div>}
      {!isArr && side.folders && side.folders.length > 1 && (
        <div className="mt-1 text-[11px] text-red-300">Folders: {side.folders.join(' · ')}</div>
      )}
    </div>
  )
}
