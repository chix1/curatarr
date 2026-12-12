export type Video = { codec?: string; codec_name?: string; profile?: string; width?: number; height?: number; hdr?: string | null; dynamic_range?: string; resolution?: string; bits?: number; bitrate?: number; fps?: string }
export type Audio = { index: number; codec?: string; profile?: string; channels?: number; layout?: string; language?: string | null; raw_language?: string; title?: string; default?: boolean; bitrate?: number }
export type Subtitle = { index: number; codec?: string; language?: string | null; raw_language?: string; title?: string; default?: boolean; forced?: boolean; sdh?: boolean }
export type Sidecar = { file: string; format: string; language?: string | null; forced?: boolean; sdh?: boolean; size?: number }

export type MediaFile = {
  id: number; plex_path: string; local_path?: string; size?: number; container?: string; duration?: number
  video?: Video | null; audio?: Audio[] | null; subtitles?: Subtitle[] | null; sidecars?: Sidecar[] | null
  sub_langs: string[]; probe_status?: 'ok' | 'error' | 'missing' | null; probe_error?: string; probed_at?: string
}

export type ListItem = {
  id: number; kind: 'movie' | 'show'; title: string; year?: number; plex_thumb?: string; plex_matched: number
  arr_id?: number | null; arr_monitored?: number | null; arr_quality?: string | null; video?: Video | null
  sub_langs: string[]; probe_status?: string | null; size?: number; missing_subs: number; not_scanned: number
  hdr: number; av1: number; episode_count?: number; file_count?: number
  dynamic_range?: string | null; video_codec?: string | null; resolution?: string | null; audio_best?: string | null
  cf_score?: number | null; cf_min?: number | null; cf_cutoff?: number | null; cf_below?: number
  rating?: number | null; audience_rating?: number | null; rating_source?: string | null; audience_rating_source?: string | null
  final_state?: 'ok' | 'changed' | null; final_eps?: number
}

export type Episode = {
  id: number; title: string; season: number; episode: number; video?: Video | null; audio?: Audio[] | null
  sub_langs: string[]; probe_status?: string | null; size?: number; plex_path?: string; final_state?: 'ok' | 'changed' | null
}

export type Item = {
  id: number; kind: 'movie' | 'show' | 'episode'; title: string; year?: number; season?: number; episode?: number
  summary?: string; plex_key: string; plex_guid?: string; plex_matched: number; plex_thumb?: string; plex_art?: string
  tmdb_id?: string; imdb_id?: string; tvdb_id?: string; arr_id?: number | null; arr_monitored?: number | null
  arr_path?: string; arr_quality?: string; meta: Record<string, any>; files: MediaFile[]; episodes?: Episode[]
  parent?: { id: number; title: string; year?: number }; parent_id?: number | null; languages: string[]
  links: Record<string, string>
  final?: { state: 'ok' | 'changed'; locked_at: string; note?: string | null } | null
}

export type Job = {
  id: number; kind: string; title: string; status: 'queued' | 'running' | 'paused' | 'done' | 'failed' | 'cancelled'
  progress: number; total?: number | null; done: number; message?: string; item_id?: number | null
  created_at: string; started_at?: string; finished_at?: string
}

export type Activity = {
  id: number; ts: string; level: 'info' | 'success' | 'warning' | 'error'; source: string
  item_id?: number | null; job_id?: number | null; message: string; detail?: any
}

export type Connection = {
  id: number; kind: string; name: string; url: string; enabled: number; status?: 'ok' | 'error' | null
  status_message?: string; checked_at?: string; has_key: boolean; key_hint: string
}

export type Settings = {
  path_mappings: { from: string; to: string }[]
  subtitle_languages: string[]
  sync_interval_hours: number
  scan_workers: number
  verify_batch_size: number
}

export type Stats = { movies: number; shows: number; episodes: number; files: number; scanned: number; unreachable: number; missing_subs: number; av1: number; bytes: number }

export class ApiError extends Error {}

export async function api<T = any>(path: string, init?: RequestInit & { json?: unknown }): Promise<T> {
  const { json, ...rest } = init ?? {}
  const res = await fetch('/api' + path, {
    ...rest,
    headers: json !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: json !== undefined ? JSON.stringify(json) : rest.body,
  })
  if (!res.ok) {
    let msg = res.statusText
    try { msg = (await res.json()).detail ?? msg } catch { /* not json */ }
    throw new ApiError(typeof msg === 'string' ? msg : JSON.stringify(msg))
  }
  return res.status === 204 ? (undefined as T) : res.json()
}

export const imageUrl = (id: number, w = 300, type: 'poster' | 'art' = 'poster') => `/api/items/${id}/image?w=${w}&type=${type}`

export function formatBytes(n?: number | null) {
  if (!n) return '–'
  const u = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let v = n
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++ }
  return `${v.toFixed(v >= 100 || i === 0 ? 0 : 1)} ${u[i]}`
}

export function resolution(v?: Video | null) {
  if (!v?.width) return null
  const w = v.width, h = v.height ?? 0
  if (w >= 3800 || h >= 2100) return '4K'
  if (w >= 1900 || h >= 1060) return '1080p'
  if (w >= 1260 || h >= 700) return '720p'
  return `${h}p`
}

export function channels(n?: number) {
  if (!n) return ''
  return ({ 1: '1.0', 2: '2.0', 6: '5.1', 8: '7.1' } as Record<number, string>)[n] ?? `${n}ch`
}

export function timeAgo(ts?: string) {
  if (!ts) return ''
  const d = new Date(ts.includes('T') ? ts : ts.replace(' ', 'T') + 'Z')
  const s = Math.round((Date.now() - d.getTime()) / 1000)
  if (s < 45) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  return d.toLocaleDateString()
}
