export type SubIssue = {
  code: string; count: number; severity: 'high' | 'medium' | 'low' | 'info'; auto: boolean
  examples: { t: number | null; text: string; hl?: string[] }[]
  words?: string[]; pct?: number; detected?: string
  fps?: string | null; last?: number; duration?: number
}
export type SubTrack = {
  id: number; item_id: number; media_file_id: number; kind: 'external' | 'embedded'; ref: string
  format?: string; language?: string; forced: boolean; sdh: boolean
  status: 'pending' | 'ok' | 'embedded' | 'image' | 'error' | 'missing'; error?: string
  score?: number | null; score_after?: number | null; band?: Band | null; band_after?: Band | null
  detected_lang?: string | null; title?: string | null; language_name?: string | null; format_name?: string
  default?: boolean; approved_at?: string | null; approved_changed?: boolean; episode_label?: string; episode_title?: string
  role?: 'winner' | 'duplicate' | 'sdh_copy' | 'forced' | 'alternative' | 'image' | 'unread' | 'unwanted'; slot?: string
  same_as_winner?: number | null
  bazarr_score?: { score: string; embedded?: boolean; provider?: string | null; when?: string | null; action?: string } | null
  encoding?: string | null; analysed_at?: string | null
  metrics: Record<string, unknown> & { cues?: number; words?: number; unknown_pct?: number | null; last?: number }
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

export const ISSUE_ORDER = ['wrong_language', 'past_end', 'encoding', 'ocr', 'unknown_words', 'ads',
  'missing_space', 'timing', 'few_lines', 'long_lines', 'hi']

export function issueText(i: SubIssue, labels: Record<string, string>): string {
  const label = labels[i.code] ?? i.code
  switch (i.code) {
    case 'wrong_language': return `${label}: looks like ${i.detected}`
    case 'past_end': return `${label}${i.fps ? ` · likely ${i.fps}` : ''}`
    case 'unknown_words': return `${label} ${i.pct}%`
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

export type FixSignal = { name: string; kind: string; trusted: boolean; confident: boolean; offset?: number | null; prominence?: number | null; usable?: boolean; why?: string }
export type FixStep = { kept?: { t: number; text: string; why: string }[]; reference_id?: number | null; differs?: boolean; verdict?: string; basis?: string[]; signals?: FixSignal[]; tool: string; what: string; changed?: number; skipped?: string; error?: string; missing?: number; source?: string; sections?: { from: number; to: number; delta: number; cues: number }[]
  offset?: number | null; scale?: number | null; applied?: boolean; reference?: string; trusted?: boolean; note?: string }
export type SubFix = {
  id: number; subtitle_id: number; status: 'pending' | 'applied'; created_at: string; target_name?: string
  message?: string | null; score_before?: number | null; score_after?: number | null; backup?: string | null
  steps: FixStep[]; changes: { t: number; old: string | null; new: string | null }[]
  auto?: number; review?: string | null; kind?: 'fix' | 'translation'; language?: string | null
}
export type TranslateCandidate = {
  target: string; target_name: string; source_id: number; source: string; source_name: string; source_ref: string
  lines: number; chars: number; why: string; replaces: string | null; pending: number | null
}
export const ROLE_LABEL: Record<string, string> = {
  duplicate: 'Same text as the chosen one', sdh_copy: 'SDH version of the chosen one', forced: 'Forced (not needed)',
  alternative: 'Alternative', image: 'Image subtitle', unread: 'Embedded, not read yet', unwanted: 'Language not wanted',
}

export type CleanupEntry = {
  subtitle_id: number; kind: 'external' | 'embedded'; name: string; language: string | null; role: string; reason: string
  same_as_winner: number | null; keeps: string | null; ready: boolean; why_not: string | null
}
export type TrashEntry = { id: number; name: string; language: string | null; role: string; reason: string; via: 'bazarr' | 'curatarr'; removed_at: string }
export type Cleanup = { external: CleanupEntry[]; embedded: CleanupEntry[]; trash: TrashEntry[]; ready: number }
export type CleanupTitle = {
  id: number; title: string; year: number | null; kind: string; season: number | null; episode: number | null; show_title: string | null
  ready: number; waiting: number; files: Pick<CleanupEntry, 'name' | 'language' | 'role' | 'reason' | 'ready' | 'why_not'>[]
}
export type CleanupOverview = { titles: CleanupTitle[]; ready: number; waiting: number; in_trash: number; trash_days: number }

export type ReviewProposal = {
  id: number; subtitle_id: number; item_id: number; created_at: string; review: string | null; auto: number
  score_before: number | null; score_after: number | null; ref: string; language: string | null
  title: string; year: number | null; kind: string; season: number | null; episode: number | null; show_title: string | null
  changed: number; timing: number | null; fix_kind?: 'fix' | 'translation'; target_language?: string | null
}
export type ReviewList = { proposals: ReviewProposal[]; auto_saved: number; settings: Record<string, number> }

export type StripFile = {
  media_file_id: number; file: string; size: number | null; ready: boolean; why_not: string | null
  tracks: { subtitle_id: number; ref: string; language: string; title: string | null; forced: boolean; sdh: boolean; format: string | null; replaced_by: string }[]
}
export type StripOverview = {
  titles: { id: number; title: string; year: number | null; kind: string; season: number | null; episode: number | null; show_title: string | null; files: StripFile[]; ready: number }[]
  ready_files: number; done: number
}
