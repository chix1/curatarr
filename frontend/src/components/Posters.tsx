import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, Loader2, Search } from 'lucide-react'
import clsx from 'clsx'
import { api, imageUrl } from '../lib/api'

type Asset = { name: string; path: string; type: string; image: string; modified?: number }
type Where = { found: boolean; library: string | null; folder: string; base: string; assets: Asset[]; kind: string; seasons: number[]; season: number | null }
type Candidate = { source: string; preview: string; url: string; language?: string | null; votes?: number | null; width?: number; height?: number }

const seasonFile = (n: number) => `Season${String(n).padStart(2, '0')}.jpg`
const label = (file: string) => file === 'poster.jpg' ? 'Poster' : file === 'background.jpg' ? 'Background'
  : file === 'Season00.jpg' ? 'Specials' : `Season ${Number(file.replace(/\D/g, ''))}`

export default function Posters({ itemId, posterId }: { itemId: number; posterId: number }) {
  const qc = useQueryClient()
  const where = useQuery({ queryKey: ['item', itemId, 'posters'], queryFn: () => api<Where>(`/items/${itemId}/posters`), retry: false })
  const [file, setFile] = useState<string>('poster.jpg')
  const [pick, setPick] = useState<Candidate | null>(null)
  const [styled, setStyled] = useState(true)
  const search = useMutation({ mutationFn: (f: string) => api<{ results: Candidate[] }>(`/items/${itemId}/posters/search`, { method: 'POST', json: { file: f } }) })
  const replace = useMutation({
    mutationFn: () => api<{ queued: boolean }>(`/items/${itemId}/posters/replace`, { method: 'POST', json: { file, url: pick!.url, styled } }),
    onSuccess: () => { setTimeout(() => qc.invalidateQueries({ queryKey: ['item', itemId, 'posters'] }), 4000) },
  })

  if (where.isLoading) return <p className="text-sm text-zinc-500">Asking Posterizarr…</p>
  if (where.error) return <p className="text-sm text-zinc-400">{(where.error as Error).message}</p>
  const w = where.data!
  const have = new Map(w.assets.map((a) => [a.name, a]))
  const files = ['poster.jpg', 'background.jpg', ...(w.kind === 'show' ? w.seasons.map(seasonFile) : [])]
  for (const a of w.assets) if (!files.includes(a.name) && /^(poster|background|Season\d+)\.jpg$/.test(a.name)) files.push(a.name)
  const choose = (f: string) => { setFile(f); setPick(null); search.reset(); replace.reset() }
  const results = search.data?.results ?? []
  const wide = file === 'background.jpg'

  return (
    <div className="space-y-5">
      <p className="text-xs text-zinc-500">
        Posterizarr · <span className="text-zinc-400">{w.base}</span>
        {!w.found && <span className="text-amber-300/90"> – no artwork from Posterizarr yet; a new one is made here</span>}
      </p>

      <div className="flex flex-wrap items-end gap-3">
        <figure className="w-28">
          <img src={imageUrl(posterId, 300)} alt="" className="aspect-[2/3] w-full rounded-lg bg-zinc-800 object-cover ring-1 ring-zinc-800" />
          <figcaption className="mt-1 text-center text-[11px] text-zinc-500">In Plex now</figcaption>
        </figure>
        <div className="mx-1 h-24 w-px bg-zinc-800" />
        {files.map((f) => {
          const a = have.get(f)
          const bg = f === 'background.jpg'
          return (
            <button key={f} onClick={() => choose(f)} className={clsx('text-left', bg ? 'w-48' : 'w-28')}>
              {a ? <img src={a.image} alt="" loading="lazy" className={clsx('w-full rounded-lg bg-zinc-800 object-cover', bg ? 'aspect-video' : 'aspect-[2/3]',
                file === f ? 'ring-2 ring-amber-500' : 'ring-1 ring-zinc-800 hover:ring-zinc-600')} />
                : <div className={clsx('flex w-full items-center justify-center rounded-lg border border-dashed text-[11px] text-zinc-600', bg ? 'aspect-video' : 'aspect-[2/3]',
                  file === f ? 'border-amber-500' : 'border-zinc-700 hover:border-zinc-500')}>none</div>}
              <div className={clsx('mt-1 text-center text-[11px]', file === f ? 'text-amber-300' : 'text-zinc-500')}>{label(f)}</div>
            </button>
          )
        })}
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <button onClick={() => { setPick(null); replace.reset(); search.mutate(file) }} disabled={search.isPending}
          className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 px-3 py-1.5 text-sm hover:border-amber-500/60">
          {search.isPending ? <Loader2 size={14} className="animate-spin" /> : <Search size={14} />}Find a new {label(file).toLowerCase()}
        </button>
        {search.data && <span className="text-xs text-zinc-500">{results.length} from TMDB, TVDB and Fanart.tv</span>}
        {search.error && <span className="text-sm text-red-300">{(search.error as Error).message}</span>}
      </div>

      {results.length > 0 && (
        <div className={clsx('grid gap-3', wide ? 'grid-cols-2 md:grid-cols-3 xl:grid-cols-4' : 'grid-cols-3 md:grid-cols-5 xl:grid-cols-7')}>
          {results.map((r) => (
            <button key={r.url} onClick={() => { setPick(r); replace.reset() }} className="text-left">
              <img src={r.preview} alt="" loading="lazy" referrerPolicy="no-referrer"
                className={clsx('w-full rounded-lg bg-zinc-800 object-cover', wide ? 'aspect-video' : 'aspect-[2/3]',
                  pick?.url === r.url ? 'ring-2 ring-amber-500' : 'ring-1 ring-zinc-800 hover:ring-zinc-600')} />
              <div className="mt-1 flex flex-wrap gap-1 text-[10px] text-zinc-500">
                <span className="rounded bg-zinc-800 px-1">{r.source}</span>
                <span className="rounded bg-zinc-800 px-1">{r.language ? r.language.toUpperCase() : 'no text'}</span>
                {r.width ? <span>{r.width}×{r.height}</span> : null}
              </div>
            </button>
          ))}
        </div>
      )}

      {pick && (
        <div className="sticky bottom-4 flex flex-wrap items-center gap-4 rounded-xl border border-zinc-700 bg-zinc-900/95 px-4 py-3 text-sm shadow-xl backdrop-blur">
          <img src={pick.preview} alt="" className={clsx('rounded object-cover', wide ? 'h-12 w-20' : 'h-16 w-11')} />
          <label className="flex items-center gap-2 text-zinc-300" title="Posterizarr runs it through Manual Mode – its text, overlays and borders – and uploads it to Plex (with Upload2Plex on). Off: the picture is used as it is and reaches Plex on Posterizarr's next run.">
            <input type="checkbox" checked={styled} onChange={(e) => setStyled(e.target.checked)} className="accent-amber-500" />
            Posterizarr style (text and overlays), sent to Plex
          </label>
          <button onClick={() => replace.mutate()} disabled={replace.isPending || replace.isSuccess}
            className="ml-auto inline-flex items-center gap-1.5 rounded-lg bg-amber-500 px-3 py-1.5 font-medium text-zinc-950 hover:bg-amber-400 disabled:opacity-60">
            {replace.isPending ? <Loader2 size={14} className="animate-spin" /> : replace.isSuccess ? <Check size={14} /> : null}
            {replace.isSuccess ? (replace.data?.queued ? 'Queued in Posterizarr' : 'Handed to Posterizarr') : `Use as ${label(file).toLowerCase()}`}
          </button>
          {replace.error && <span className="w-full text-red-300">{(replace.error as Error).message}</span>}
          {replace.isSuccess && <span className="w-full text-xs text-zinc-400">
            {replace.data?.queued ? 'Posterizarr is busy with a run; it does this as soon as it’s done.' : 'Posterizarr is making it now and tells Plex when it’s done.'}</span>}
        </div>
      )}
    </div>
  )
}
