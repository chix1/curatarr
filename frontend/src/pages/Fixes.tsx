import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Link2, Palette, ScanLine } from 'lucide-react'
import clsx from 'clsx'
import { api, imageUrl } from '../lib/api'

type Row = { file_id: number; item_id: number; poster_id: number; title: string; subtitle: string; file: string; video: string
  status: string; reason: string; target?: { label: string } }
type Overview = { counts: Record<string, number>; items: Row[] }

const STATUS: { id: string; label: string; hint: string; tone: string }[] = [
  { id: 'fixable', label: 'Ready to fix', hint: '8-bit SDR MKV without colour info. Safe to tag.', tone: 'bg-emerald-500' },
  { id: 'hardlinked', label: 'Waiting for hard link', hint: 'Still shared with the torrent client. Fixed once qbit_manage has removed the torrent.', tone: 'bg-sky-500' },
  { id: 'review', label: 'Needs review', hint: '10-bit or more without colour info – could be HDR with broken metadata. Never changed automatically.', tone: 'bg-amber-500' },
  { id: 'unsupported', label: 'Not MKV', hint: 'Can only be fixed by remuxing. Not done yet.', tone: 'bg-zinc-500' },
  { id: 'rescan', label: 'Colour not read yet', hint: 'Scanned before Curatarr recorded colour info.', tone: 'bg-zinc-500' },
]

export default function Fixes() {
  const [status, setStatus] = useState('fixable')
  const { data } = useQuery({ queryKey: ['items', 'fixes', 'color', status], queryFn: () => api<Overview>(`/fixes/color?status=${status}`) })
  const apply = useMutation({ mutationFn: (ids?: number[]) => api('/fixes/color/apply', { method: 'POST', json: { file_ids: ids ?? null } }) })
  const rescan = useMutation({ mutationFn: () => api('/fixes/color/rescan', { method: 'POST' }) })
  const recheck = useMutation({ mutationFn: () => api('/hardlinks/recheck', { method: 'POST' }) })
  const current = STATUS.find((s) => s.id === status)!
  const count = data?.counts[status] ?? 0

  return (
    <div className="px-8 py-6">
      <h1 className="text-2xl font-semibold">Fixes</h1>
      <p className="text-sm text-zinc-500">Changes written into the files themselves. Each one is logged, and Plex is told to re-read the file.</p>

      <section className="mt-6 rounded-xl border border-zinc-800 bg-zinc-900/40 p-4">
        <div className="flex items-center gap-2 text-lg font-semibold"><Palette size={18} className="text-amber-400" />Missing colour info</div>
        <p className="mt-1 max-w-3xl text-sm text-zinc-400">
          Plex shows SDR files without colour info as “unknown”. Curatarr writes BT.709 (HD) or BT.601 (SD) into the MKV header with
          mkvpropedit. The video itself is not touched.
        </p>
        <div className="mt-4 grid grid-cols-2 gap-3 md:grid-cols-5">
          {STATUS.map((s) => (
            <button key={s.id} onClick={() => setStatus(s.id)} className={clsx('rounded-xl border p-3 text-left transition',
              status === s.id ? 'border-amber-500/60 bg-amber-500/10' : 'border-zinc-800 bg-zinc-900/50 hover:border-zinc-600')}>
              <div className="flex items-center gap-2 text-2xl font-semibold tabular-nums"><span className={clsx('h-2 w-2 rounded-full', s.tone)} />{data?.counts[s.id] ?? '…'}</div>
              <div className="mt-1 text-xs text-zinc-400">{s.label}</div>
            </button>
          ))}
        </div>
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <p className="flex-1 text-sm text-zinc-500">{current.hint}</p>
          {status === 'fixable' && count > 0 && (
            <button onClick={() => confirm(`Write colour info into ${count} files?`) && apply.mutate(undefined)}
              className="rounded-lg bg-amber-500 px-3 py-2 text-sm font-medium text-zinc-950 hover:bg-amber-400">Fix all {count}</button>
          )}
          {status === 'hardlinked' && (
            <button onClick={() => recheck.mutate()} className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 px-3 py-2 text-sm hover:border-zinc-500">
              <Link2 size={15} />Check hard links now</button>
          )}
          {status === 'rescan' && count > 0 && (
            <button onClick={() => rescan.mutate()} className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 px-3 py-2 text-sm hover:border-zinc-500">
              <ScanLine size={15} />Read colour info ({count} files)</button>
          )}
        </div>
        {[apply, rescan, recheck].map((m, i) => m.isError && <p key={i} className="mt-2 text-sm text-red-300">{(m.error as Error).message}</p>)}

        <div className="mt-4 divide-y divide-zinc-800/70">
          {data?.items.map((r) => (
            <div key={r.file_id} className="flex items-center gap-3 py-2.5">
              <img src={imageUrl(r.poster_id, 80)} alt="" loading="lazy" className="h-12 w-8 rounded object-cover bg-zinc-800" />
              <div className="min-w-0 flex-1">
                <Link to={`/item/${r.item_id}`} className="text-sm font-medium hover:text-amber-400">{r.title}</Link>
                <span className="ml-2 text-xs text-zinc-500">{r.subtitle}</span>
                <div className="truncate font-mono text-[11px] text-zinc-500">{r.file} · {r.video}</div>
              </div>
              <div className="hidden text-xs text-zinc-400 md:block">{r.target ? `→ ${r.target.label}` : r.reason}</div>
              {r.status === 'fixable' && (
                <button onClick={() => apply.mutate([r.file_id])} className="rounded-lg border border-zinc-700 px-2.5 py-1 text-xs hover:border-amber-500/60">Fix</button>
              )}
            </div>
          ))}
          {data && data.items.length === 0 && <p className="py-4 text-sm text-zinc-500">Nothing here.</p>}
          {data && count > data.items.length && <p className="pt-3 text-xs text-zinc-500">Showing {data.items.length} of {count}.</p>}
        </div>
      </section>
    </div>
  )
}
