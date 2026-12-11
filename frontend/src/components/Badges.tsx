import clsx from 'clsx'
import type { ReactNode } from 'react'

type Tone = 'neutral' | 'good' | 'bad' | 'warn' | 'accent' | 'info'

const tones: Record<Tone, string> = {
  neutral: 'bg-zinc-800 text-zinc-300 ring-zinc-700',
  good: 'bg-emerald-500/15 text-emerald-300 ring-emerald-500/30',
  bad: 'bg-red-500/15 text-red-300 ring-red-500/30',
  warn: 'bg-amber-500/15 text-amber-300 ring-amber-500/30',
  accent: 'bg-violet-500/15 text-violet-300 ring-violet-500/30',
  info: 'bg-sky-500/15 text-sky-300 ring-sky-500/30',
}

export function Badge({ children, tone = 'neutral', title, className }:
  { children: ReactNode; tone?: Tone; title?: string; className?: string }) {
  return (
    <span title={title} className={clsx('inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-semibold uppercase tracking-wide ring-1 ring-inset', tones[tone], className)}>
      {children}
    </span>
  )
}

export function LangChips({ wanted, have }: { wanted: string[]; have: string[] }) {
  return (
    <span className="inline-flex flex-wrap gap-1">
      {wanted.map((l) => (
        <Badge key={l} tone={have.includes(l) ? 'good' : 'bad'} title={have.includes(l) ? `${l} subtitles present` : `${l} subtitles missing`}>
          {l}
        </Badge>
      ))}
    </span>
  )
}
