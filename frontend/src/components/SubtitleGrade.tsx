import clsx from 'clsx'

const tone: Record<string, string> = {
  A: 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30',
  B: 'bg-lime-500/15 text-lime-300 ring-lime-500/30',
  C: 'bg-amber-500/15 text-amber-300 ring-amber-500/30',
  D: 'bg-orange-500/15 text-orange-300 ring-orange-500/30',
  F: 'bg-red-500/15 text-red-300 ring-red-500/30',
}

export function GradeBadge({ grade, after, size = 'md', title }: { grade?: string | null; after?: string | null; size?: 'sm' | 'md'; title?: string }) {
  if (!grade) return <span className={clsx('inline-flex items-center justify-center rounded-md bg-zinc-800 text-zinc-500 ring-1 ring-inset ring-zinc-700', size === 'sm' ? 'h-6 w-6 text-xs' : 'h-9 w-9 text-sm')}>–</span>
  return (
    <span className="inline-flex items-center gap-1" title={title}>
      <span className={clsx('inline-flex items-center justify-center rounded-md font-semibold ring-1 ring-inset', tone[grade], size === 'sm' ? 'h-6 w-6 text-xs' : 'h-9 w-9 text-base')}>{grade}</span>
      {after && after !== grade && (
        <span className="text-xs text-zinc-500" title="Expected grade after the safe automatic fixes">→ <span className={clsx('rounded px-1 font-semibold ring-1 ring-inset', tone[after])}>{after}</span></span>
      )}
    </span>
  )
}
