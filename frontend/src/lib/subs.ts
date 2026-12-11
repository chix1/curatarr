export type SubIssue = {
  code: string; count: number; severity: 'high' | 'medium' | 'low' | 'info'; auto: boolean
  examples: { t: number | null; text: string; hl?: string[] }[]
  words?: string[]; pct?: number; sure?: number; ambiguous?: number; detected?: string
  fps?: string | null; last?: number; duration?: number; aao_pct?: number
}
export type SubTrack = {
  id: number; item_id: number; media_file_id: number; kind: 'external' | 'embedded'; ref: string
  format?: string; language?: string; forced: boolean; sdh: boolean
  status: 'pending' | 'ok' | 'embedded' | 'image' | 'error' | 'missing'; error?: string
  score?: number | null; score_after?: number | null; band?: Band | null; band_after?: Band | null
  detected_lang?: string | null; title?: string | null; language_name?: string | null; format_name?: string
  default?: boolean; approved_at?: string | null; approved_changed?: boolean; episode_label?: string; episode_title?: string
  encoding?: string | null; analysed_at?: string | null
  metrics: Record<string, unknown> & { cues?: number; words?: number; unknown_pct?: number | null; aao_pct?: number | null; last?: number }
  issues: SubIssue[]
}
export type SubListItem = Omit<SubTrack, 'title'> & {
  title: string; year?: number; item_kind: string; season?: number; episode?: number
  parent_title?: string; parent_id?: number
}
export type Band = 'green' | 'yellow' | 'orange' | 'red'
export type SubOverview = {
  bands: Record<Band, number>; approved: number; embedded_unread: number; status: Record<string, number>; auto_fixable: number
  issues: Record<string, number>; labels: Record<string, string>; missing: Record<string, number>
  files_pending: number; dictionaries: Record<string, boolean>
}

export const ISSUE_ORDER = ['wrong_language', 'past_end', 'encoding', 'no_aao', 'aao', 'ocr', 'unknown_words', 'ads',
  'missing_space', 'timing', 'few_lines', 'long_lines', 'hi']

export function issueText(i: SubIssue, labels: Record<string, string>): string {
  const label = labels[i.code] ?? i.code
  switch (i.code) {
    case 'wrong_language': return `${label}: looks like ${i.detected}`
    case 'past_end': return `${label}${i.fps ? ` · likely ${i.fps}` : ''}`
    case 'unknown_words': return `${label} ${i.pct}%`
    case 'aao': return `${label} · ${i.sure} likely${i.ambiguous ? `, ${i.ambiguous} unclear` : ''} – check in context`
    case 'no_aao': return label
    case 'hi': return `${label} · ${i.count} lines`
    default: return `${label} · ${i.count}`
  }
}

export const fmtTime = (t?: number | null) => {
  if (t == null) return ''
  const s = Math.max(0, Math.floor(t))
  return `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
}

export type BazarrStatus = {
  known: boolean; kind: 'movie' | 'episode' | 'series'; reason?: string
  state?: 'locked' | 'lock_lost' | 'unmanaged' | 'wanted' | 'upgradable' | 'complete'; why?: string
  profile?: { id: number; name?: string } | null; profile_languages?: string[]; missing?: string[]
  present?: { language: string; path?: string; embedded: boolean }[]
  history?: { action: string; when?: string; language: string; provider?: string; score?: string; description?: string
    upgradable: boolean; matches: string[]; dont_matches: string[] }[]
  lock?: { kind: string; locked_at: string; previous_profile?: number | null } | null; series_title?: string
}
export type BazarrResult = {
  provider: string; language: string; score: number; orig_score?: number; hi: boolean; forced: boolean
  release_info: string[]; matches: string[]; dont_matches: string[]; uploader?: string; url?: string
  original_format?: string; subtitle: string
}
