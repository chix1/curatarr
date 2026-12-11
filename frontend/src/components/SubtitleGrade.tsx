import clsx from 'clsx'
import type { Band } from '../lib/subs'

const tone: Record<Band, string> = {
  green: 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30',
  yellow: 'bg-yellow-500/15 text-yellow-300 ring-yellow-500/30',
  orange: 'bg-orange-500/15 text-orange-300 ring-orange-500/30',
  red: 'bg-red-500/15 text-red-300 ring-red-500/30',
}

export const bandOf = (score?: number | null): Band | null =>
  score == null ? null : score >= 90 ? 'green' : score >= 75 ? 'yellow' : score >= 50 ? 'orange' : 'red'

/** A 0–100 score in its colour: green ≥ 90, yellow ≥ 75, orange ≥ 50, red below. */
export function ScorePill({ score, after, size = 'md', title }: { score?: number | null; after?: number | null; size?: 'sm' | 'md'; title?: string }) {
  const b = bandOf(score)
  const box = size === 'sm' ? 'h-6 min-w-[2rem] px-1 text-xs' : 'h-8 min-w-[2.75rem] px-1.5 text-sm'
  if (b == null) return <span className={clsx('inline-flex items-center justify-center rounded-md bg-zinc-800 text-zinc-500 ring-1 ring-inset ring-zinc-700', box)}>–</span>
  const ab = bandOf(after)
  return (
    <span className="inline-flex items-center gap-1" title={title}>
      <span className={clsx('inline-flex items-center justify-center rounded-md font-semibold tabular-nums ring-1 ring-inset', tone[b], box)}>{score}</span>
      {after != null && ab && after > (score ?? 0) && (
        <span className="text-xs text-zinc-500" title="Expected score after the safe automatic fixes">
          → <span className={clsx('rounded px-1 font-semibold tabular-nums ring-1 ring-inset', tone[ab])}>{after}</span>
        </span>
      )}
    </span>
  )
}
