import { Link } from 'react-router-dom'
import clsx from 'clsx'
import { AlertTriangle, CheckCircle2, Info, XCircle } from 'lucide-react'
import type { Activity } from '../lib/api'

const icon = {
  info: <Info size={15} className="text-sky-400" />,
  success: <CheckCircle2 size={15} className="text-emerald-400" />,
  warning: <AlertTriangle size={15} className="text-amber-400" />,
  error: <XCircle size={15} className="text-red-400" />,
}

const sourceColor: Record<string, string> = {
  plex: 'text-amber-300', radarr: 'text-yellow-300', sonarr: 'text-sky-300', bazarr: 'text-violet-300',
  posterizarr: 'text-pink-300', ffprobe: 'text-teal-300', curatarr: 'text-zinc-300',
}

export default function ActivityList({ rows, showItemLinks = true }: { rows: Activity[]; showItemLinks?: boolean }) {
  if (!rows.length) return <p className="py-6 text-sm text-zinc-500">Nothing has happened yet.</p>
  return (
    <ul className="divide-y divide-zinc-800/70">
      {rows.map((a) => (
        <li key={a.id} className="flex items-start gap-3 py-2.5 text-sm">
          <span className="mt-0.5 shrink-0">{icon[a.level] ?? icon.info}</span>
          <span className="w-24 shrink-0 text-xs tabular-nums text-zinc-500" title={a.ts}>
            {new Date(a.ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}
          </span>
          <span className={clsx('w-20 shrink-0 text-xs font-semibold uppercase tracking-wide', sourceColor[a.source] ?? 'text-zinc-400')}>
            {a.source}
          </span>
          <span className={clsx('min-w-0 flex-1', a.level === 'error' ? 'text-red-200' : 'text-zinc-300')}>
            {a.message}
            {showItemLinks && a.item_id && (
              <Link to={`/item/${a.item_id}`} className="ml-2 text-xs text-amber-400 hover:underline">open</Link>
            )}
            {a.detail?.body && <code className="mt-1 block truncate text-xs text-zinc-500">{a.detail.body}</code>}
          </span>
        </li>
      ))}
    </ul>
  )
}
