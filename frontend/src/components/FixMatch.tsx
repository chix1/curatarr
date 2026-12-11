import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Search, X } from 'lucide-react'
import { api } from '../lib/api'

type Result = { guid: string; name: string; year?: number; score?: number; summary?: string; query?: string }

/** Search Plex for the right title and apply it. The first search uses Radarr/Sonarr's title and IMDb id. */
export default function FixMatch({ itemId, title, onClose }: { itemId: number; title: string; onClose: () => void }) {
  const [q, setQ] = useState('')
  const [year, setYear] = useState('')
  const [search, setSearch] = useState<{ q: string; year: string } | null>(null)
  const params = search ? `?title=${encodeURIComponent(search.q)}${search.year ? `&year=${search.year}` : ''}` : ''
  const results = useQuery({ queryKey: ['matches', itemId, params], queryFn: () => api<Result[]>(`/items/${itemId}/matches${params}`), staleTime: 0 })
  const apply = useMutation({ mutationFn: (r: Result) => api(`/items/${itemId}/match`, { method: 'POST', json: { guid: r.guid, name: r.name, year: r.year } }), onSuccess: onClose })

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-6" onClick={onClose}>
      <div className="w-full max-w-2xl rounded-2xl border border-zinc-700 bg-zinc-900 p-5 shadow-2xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-semibold">Fix match · {title}</h2>
          <button onClick={onClose} className="text-zinc-400 hover:text-zinc-100"><X size={18} /></button>
        </div>
        <form className="mt-4 flex gap-2" onSubmit={(e) => { e.preventDefault(); setSearch({ q, year }) }}>
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Title, or imdb-tt0123456"
            className="flex-1 rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm outline-none focus:border-amber-500/60" />
          <input value={year} onChange={(e) => setYear(e.target.value)} placeholder="Year" className="w-24 rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm outline-none" />
          <button className="inline-flex items-center gap-1 rounded-lg bg-zinc-700 px-3 text-sm hover:bg-zinc-600"><Search size={15} />Search</button>
        </form>
        <div className="mt-4 max-h-96 space-y-2 overflow-y-auto">
          {results.isFetching && <p className="text-sm text-zinc-500">Asking Plex…</p>}
          {results.error && <p className="text-sm text-red-300">{(results.error as Error).message}</p>}
          {!results.isFetching && results.data?.length === 0 && <p className="text-sm text-zinc-500">Plex found nothing. Try another title or an IMDb id.</p>}
          {results.data?.map((r) => (
            <div key={r.guid} className="flex items-start gap-3 rounded-lg border border-zinc-800 bg-zinc-950/60 p-3">
              <div className="min-w-0 flex-1">
                <div className="font-medium">{r.name} <span className="font-normal text-zinc-500">{r.year}</span>
                  {r.score != null && <span className="ml-2 text-xs text-zinc-500">{r.score}%</span>}</div>
                {r.summary && <p className="mt-0.5 line-clamp-2 text-xs text-zinc-400">{r.summary}</p>}
                <p className="mt-0.5 font-mono text-[11px] text-zinc-600">{r.guid}</p>
              </div>
              <button onClick={() => apply.mutate(r)} disabled={apply.isPending}
                className="shrink-0 rounded-lg bg-amber-500 px-3 py-1.5 text-sm font-medium text-zinc-950 hover:bg-amber-400">Use this</button>
            </div>
          ))}
        </div>
        {apply.isError && <p className="mt-2 text-sm text-red-300">{(apply.error as Error).message}</p>}
      </div>
    </div>
  )
}
