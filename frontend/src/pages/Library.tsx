import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { ArrowDownUp, Search } from 'lucide-react'
import clsx from 'clsx'
import { api, imageUrl, resolution, type ListItem, type Stats } from '../lib/api'
import { Badge } from '../components/Badges'

const FILTERS = [
  { id: 'missing_subs', label: 'Missing subtitles' },
  { id: 'missing_meta', label: 'Missing metadata' },
  { id: 'cf_below', label: 'Below CF cutoff' },
  { id: 'not_scanned', label: 'Not scanned' },
  { id: 'not_av1', label: 'Not AV1' },
  { id: 'av1', label: 'AV1' },
  { id: 'hdr', label: 'HDR' },
  { id: 'no_arr', label: 'Not in Arr' },
  { id: 'unmonitored', label: 'Unmonitored' },
  { id: 'final', label: 'Final' },
  { id: 'not_final', label: 'Not final' },
  { id: 'final_changed', label: 'Final, file changed' },
  { id: 'plex_unmatched', label: 'Unmatched in Plex' },
]

const SORTS = [
  { id: 'title', label: 'Title' }, { id: 'added', label: 'Recently added' },
  { id: 'year', label: 'Year' }, { id: 'size', label: 'Size' },
  { id: 'rating', label: 'Critic rating' }, { id: 'audience', label: 'Audience rating' }, { id: 'cf', label: 'CF score' },
]

type Facet = { value: string; label: string; count: number }
const SELECTS: { key: string; label: string; facet: string; special?: Facet[] }[] = [
  { key: 'hdr', label: 'Dynamic range', facet: 'hdr', special: [{ value: 'HDR', label: 'Any HDR', count: 0 }, { value: 'DV', label: 'Any Dolby Vision', count: 0 }] },
  { key: 'res', label: 'Resolution', facet: 'res' },
  { key: 'codec', label: 'Video codec', facet: 'codec' },
  { key: 'audio', label: 'Best audio', facet: 'audio' },
  { key: 'alang', label: 'Audio language', facet: 'alang' },
  { key: 'slang', label: 'Subtitles', facet: 'slang' },
]

export function ratingText(value?: number | null, source?: string | null) {
  if (value == null) return null
  return source === 'Rotten Tomatoes' ? `${Math.round(value * 10)}%` : value.toFixed(1)
}

const PAGE = 60

export default function Library({ kind }: { kind: 'movie' | 'show' }) {
  const [params, setParams] = useSearchParams()
  const filters = (params.get('f') ?? '').split(',').filter(Boolean)
  const sort = params.get('sort') ?? 'title'
  const desc = params.get('desc') === '1'
  const [q, setQ] = useState(params.get('q') ?? '')
  const [debounced, setDebounced] = useState(q)

  useEffect(() => { const t = setTimeout(() => setDebounced(q), 250); return () => clearTimeout(t) }, [q])

  const update = (patch: Record<string, string | null>) => {
    const next = new URLSearchParams(params)
    for (const [k, v] of Object.entries(patch)) v ? next.set(k, v) : next.delete(k)
    setParams(next, { replace: true })
  }
  const toggle = (id: string) => {
    const set = new Set(filters)
    set.has(id) ? set.delete(id) : set.add(id)
    if (id === 'av1') set.delete('not_av1')
    if (id === 'not_av1') set.delete('av1')
    update({ f: [...set].join(',') || null })
  }

  const track = SELECTS.map((x) => [x.key, params.get(x.key) ?? ''] as const).filter(([, v]) => v)
  const trackQs = track.map(([k, v]) => `&${k}=${encodeURIComponent(v)}`).join('')
  const facets = useQuery({ queryKey: ['items', 'facets', kind], queryFn: () => api<Record<string, Facet[]>>(`/facets?kind=${kind}`) })
  const query = useInfiniteQuery({
    queryKey: ['items', kind, debounced, filters.join(','), sort, desc, trackQs],
    queryFn: ({ pageParam }) => api<{ total: number; items: ListItem[]; languages: string[] }>(
      `/items?kind=${kind}&q=${encodeURIComponent(debounced)}&filter=${filters.join(',')}&sort=${sort}&desc=${desc}${trackQs}&offset=${pageParam}&limit=${PAGE}`),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => pages.length * PAGE < last.total ? pages.length * PAGE : undefined,
  })
  const stats = useQuery({ queryKey: ['stats'], queryFn: () => api<Stats>('/stats') })

  const sentinel = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const el = sentinel.current
    if (!el) return
    const io = new IntersectionObserver((e) => {
      if (e[0].isIntersecting && query.hasNextPage && !query.isFetchingNextPage) query.fetchNextPage()
    }, { rootMargin: '800px' })
    io.observe(el)
    return () => io.disconnect()
  }, [query])

  const items = query.data?.pages.flatMap((p) => p.items) ?? []
  const total = query.data?.pages[0]?.total
  const langs = query.data?.pages[0]?.languages ?? []
  const libraryEmpty = stats.data && stats.data.movies + stats.data.shows === 0

  return (
    <div className="px-8 py-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">{kind === 'movie' ? 'Movies' : 'Series'}</h1>
          <p className="text-sm text-zinc-500">{total ?? '…'} {filters.length || debounced ? 'matching' : 'in library'}</p>
        </div>
        <div className="flex items-center gap-2">
          <div className="relative">
            <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-zinc-500" />
            <input value={q} onChange={(e) => { setQ(e.target.value); update({ q: e.target.value || null }) }}
              placeholder="Search" className="w-64 rounded-lg border border-zinc-800 bg-zinc-900 py-2 pl-9 pr-3 text-sm outline-none focus:border-amber-500/60" />
          </div>
          <select value={sort} onChange={(e) => update({ sort: e.target.value })}
            className="rounded-lg border border-zinc-800 bg-zinc-900 px-3 py-2 text-sm outline-none">
            {SORTS.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
          </select>
          <button onClick={() => update({ desc: desc ? null : '1' })} title="Reverse order"
            className={clsx('rounded-lg border border-zinc-800 p-2', desc ? 'bg-zinc-800 text-amber-400' : 'bg-zinc-900 text-zinc-400')}>
            <ArrowDownUp size={18} />
          </button>
        </div>
      </div>

      <div className="mt-4 flex flex-wrap items-center gap-2">
        {SELECTS.map((sel) => {
          const value = params.get(sel.key) ?? ''
          const options = facets.data?.[sel.facet] ?? []
          return (
            <select key={sel.key} value={value} onChange={(e) => update({ [sel.key]: e.target.value || null })}
              className={clsx('rounded-lg border px-2.5 py-1.5 text-xs outline-none',
                value ? 'border-amber-500/60 bg-amber-500/10 text-amber-200' : 'border-zinc-800 bg-zinc-900 text-zinc-400')}>
              <option value="">{sel.label}</option>
              {sel.special?.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              {options.map((o) => <option key={o.value} value={o.value}>{sel.key === 'slang' ? `Has ${o.label}` : o.label} ({o.count})</option>)}
              {sel.key === 'slang' && options.map((o) => <option key={`!${o.value}`} value={`!${o.value}`}>Missing {o.label}</option>)}
            </select>
          )
        })}
        {track.length > 0 && (
          <button onClick={() => update(Object.fromEntries(SELECTS.map((x) => [x.key, null])))} className="text-xs text-zinc-500 hover:text-zinc-200">Clear</button>
        )}
      </div>

      <div className="mt-2 flex flex-wrap gap-2">
        {FILTERS.map((f) => (
          <button key={f.id} onClick={() => toggle(f.id)} className={clsx(
            'rounded-full border px-3 py-1 text-xs font-medium transition',
            filters.includes(f.id) ? 'border-amber-500/60 bg-amber-500/15 text-amber-300' : 'border-zinc-800 bg-zinc-900 text-zinc-400 hover:text-zinc-200')}>
            {f.label}
          </button>
        ))}
      </div>

      {libraryEmpty && (
        <div className="mt-16 text-center text-zinc-400">
          <p className="text-lg">Your library is empty.</p>
          <p className="mt-1 text-sm"><Link to="/settings" className="text-amber-400 hover:underline">Connect Plex</Link> to import it.</p>
        </div>
      )}

      <div className="mt-6 grid grid-cols-[repeat(auto-fill,minmax(150px,1fr))] gap-5">
        {items.map((it) => <Card key={it.id} item={it} langs={langs} />)}
        {query.isLoading && Array.from({ length: 18 }).map((_, i) => (
          <div key={i} className="aspect-[2/3] animate-pulse rounded-xl bg-zinc-900" />
        ))}
      </div>
      <div ref={sentinel} className="h-10" />
    </div>
  )
}

function Card({ item, langs }: { item: ListItem; langs: string[] }) {
  const [err, setErr] = useState(false)
  const res = item.resolution ?? resolution(item.video)
  const isShow = item.kind === 'show'
  const dr = (item.dynamic_range ?? '').split(',').filter((d) => d && d !== 'SDR')
  const missingLangs = isShow ? [] : langs.filter((l) => !item.sub_langs.includes(l))

  return (
    <Link to={`/item/${item.id}`} className="group block">
      <div className="relative aspect-[2/3] overflow-hidden rounded-xl bg-zinc-900 ring-1 ring-zinc-800 transition group-hover:ring-2 group-hover:ring-amber-500/70">
        {item.plex_thumb && !err
          ? <img src={imageUrl(item.id, 300)} loading="lazy" onError={() => setErr(true)} alt=""
              className="h-full w-full object-cover transition duration-300 group-hover:scale-[1.03]" />
          : <div className="flex h-full items-center justify-center p-3 text-center text-sm text-zinc-500">{item.title}</div>}

        <div className="absolute left-1.5 top-1.5 flex flex-col items-start gap-1">
          {!item.plex_matched && <Badge tone="bad">Unmatched</Badge>}
          {item.final_state === 'changed' ? <Badge tone="warn" title="Locked as final, but the file changed since">Final · changed</Badge>
            : item.final_state ? <Badge tone="good" title="Locked as final">Final</Badge>
            : isShow && item.final_eps ? <Badge tone="info">{item.final_eps}/{item.episode_count} final</Badge>
            : item.arr_monitored === 0 && <Badge tone="info" title="Not monitored in Radarr/Sonarr">Unmonitored</Badge>}
          {item.cf_score != null && (
            <Badge tone={item.cf_score < 0 ? 'bad' : item.cf_below ? 'warn' : 'good'}
              title={`Custom format score${item.cf_cutoff != null ? ` · cutoff ${item.cf_cutoff}` : ''}`}>
              CF {isShow && item.cf_min != null && item.cf_min !== item.cf_score ? `${item.cf_min}–${item.cf_score}` : item.cf_score}
            </Badge>
          )}
        </div>
        <div className="absolute right-1.5 top-1.5 flex flex-col items-end gap-1">
          {res && <Badge>{res}</Badge>}
          {item.video_codec && <Badge tone={item.video_codec === 'AV1' ? 'accent' : 'neutral'}>{item.video_codec}</Badge>}
          {dr.slice(0, 1).map((d) => <Badge key={d} tone="warn">{d}</Badge>)}
          {item.audio_best && <Badge>{item.audio_best}</Badge>}
        </div>

        <div className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/90 via-black/50 to-transparent p-2 pt-8">
          <div className="flex flex-wrap gap-1">
            {item.probe_status && item.probe_status !== 'ok' && !isShow && <Badge tone="bad">{item.probe_status === 'missing' ? 'No file access' : 'Scan error'}</Badge>}
            {!isShow && item.probe_status === 'ok' && (missingLangs.length
              ? missingLangs.map((l) => <Badge key={l} tone="bad" title={`No ${l} subtitles`}>{l} sub</Badge>)
              : <Badge tone="good">Subs ✓</Badge>)}
            {isShow && item.missing_subs > 0 && <Badge tone="bad">{item.missing_subs}/{item.episode_count} missing subs</Badge>}
            {isShow && item.missing_subs === 0 && (item.episode_count ?? 0) > 0 && <Badge tone="good">Subs ✓</Badge>}
          </div>
        </div>
      </div>
      <div className="mt-2 px-0.5">
        <div className="truncate text-sm font-medium text-zinc-200">{item.title}</div>
        <div className="flex items-center gap-2 text-xs text-zinc-500">
          <span>{item.year ?? ''}{isShow && item.episode_count ? ` · ${item.episode_count} ep` : ''}</span>
          {item.rating != null && <span title={`Critics (${item.rating_source ?? 'Plex'})`} className="text-zinc-400">● {ratingText(item.rating, item.rating_source)}</span>}
          {item.audience_rating != null && <span title={`Audience (${item.audience_rating_source ?? 'Plex'})`} className="text-zinc-400">♥ {ratingText(item.audience_rating, item.audience_rating_source)}</span>}
        </div>
      </div>
    </Link>
  )
}
