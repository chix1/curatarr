import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Captions, FileWarning, Link2, Palette, ScanLine } from 'lucide-react'
import clsx from 'clsx'
import { api, imageUrl } from '../lib/api'

type Row = { file_id: number; item_id: number; poster_id: number; title: string; subtitle: string; file: string; video: string
  status: string; reason: string; target?: { label: string } }
type Overview = { counts: Record<string, number>; items: Row[] }

const STATUS: { id: string; label: string; hint: string; tone: string }[] = [
  { id: 'fixable', label: 'Ready to fix', hint: 'MKV without colour info. 8-bit is SDR; for 10-bit the first frames decide: HDR10 (with its mastering display and light levels), HLG, or SDR. Written into the header in seconds, the video untouched.', tone: 'bg-emerald-500' },
  { id: 'remux', label: 'Fixable with a remux', hint: "The video stream overrides the MKV header (common with x265), so the colour fields are rewritten in the stream's own parameter sets with a lossless remux: the picture is copied bit for bit, the result is checked before it replaces the original. Needs free space the size of the file.", tone: 'bg-emerald-700' },
  { id: 'hardlinked', label: 'Waiting for hard link', hint: "Still shared with the torrent client (the file has more than one hard link, i.e. qBittorrent still seeds it). Rewriting it would also change the torrent's copy, so it waits until qbit_manage has removed the torrent.", tone: 'bg-sky-500' },
  { id: 'review', label: 'Needs review', hint: 'Files the rules could not decide on.', tone: 'bg-amber-500' },
  { id: 'unsupported', label: "Can't be fixed here", hint: 'Not MKV, so it would need a remux into another container. Not done yet.', tone: 'bg-zinc-500' },
  { id: 'rescan', label: 'Needs reading first', hint: 'Scanned before colour info was recorded, or 10-bit files whose first frames have not been read for HDR metadata yet.', tone: 'bg-zinc-500' },
]

export default function FixDetails() {
  const [status, setStatus] = useState('fixable')
  const { data } = useQuery({ queryKey: ['items', 'fixes', 'color', status], queryFn: () => api<Overview>(`/fixes/color?status=${status}`) })
  const apply = useMutation({ mutationFn: (ids?: number[]) => api('/fixes/color/apply', { method: 'POST', json: { file_ids: ids ?? null } }) })
  const remux = useMutation({ mutationFn: (ids?: number[]) => api('/fixes/color/remux', { method: 'POST', json: { file_ids: ids ?? null } }) })
  const rescan = useMutation({ mutationFn: () => api('/fixes/color/rescan', { method: 'POST' }) })
  const recheck = useMutation({ mutationFn: () => api('/hardlinks/recheck', { method: 'POST' }) })
  const current = STATUS.find((s) => s.id === status)!
  const count = data?.counts[status] ?? 0

  return (
    <div className="px-8 py-6">
      <h1 className="text-2xl font-semibold">Fix tools</h1>
      <Link to="/fixes" className="text-xs text-zinc-500 hover:text-zinc-300">← Back to Fixes</Link>
      <p className="text-sm text-zinc-500">Changes written into the files themselves. Each one is logged, and Plex is told to re-read the file.</p>

      <DamagedFiles />

      <section className="mt-6 rounded-xl border border-zinc-800 bg-zinc-900/40 p-4">
        <div className="flex items-center gap-2 text-lg font-semibold"><Palette size={18} className="text-amber-400" />Missing colour info</div>
        <p className="mt-1 max-w-3xl text-sm text-zinc-400">
          Plex shows SDR files without colour info as “unknown”. Curatarr writes BT.709 (HD) or BT.601 (SD) into the MKV header with
          mkvpropedit. The video itself is not touched.
        </p>
        <div className="mt-4 grid grid-cols-2 gap-3 md:grid-cols-6">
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
          {status === 'remux' && count > 0 && (
            <button onClick={() => confirm(`Remux ${count} files to set their colour info? Each needs free space its own size while it runs.`) && remux.mutate(undefined)}
              className="rounded-lg bg-amber-500 px-3 py-2 text-sm font-medium text-zinc-950 hover:bg-amber-400">Remux all {count}</button>
          )}
          {status === 'hardlinked' && (
            <button onClick={() => recheck.mutate()} className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 px-3 py-2 text-sm hover:border-zinc-500">
              <Link2 size={15} />Check hard links now</button>
          )}
          {status === 'rescan' && count > 0 && (
            <button onClick={() => rescan.mutate()} className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 px-3 py-2 text-sm hover:border-zinc-500">
              <ScanLine size={15} />Read colour and HDR info ({count} files)</button>
          )}
        </div>
        {[apply, remux, rescan, recheck].map((m, i) => m.isError && <p key={i} className="mt-2 text-sm text-red-300">{(m.error as Error).message}</p>)}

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
              {r.status === 'remux' && (
                <button onClick={() => remux.mutate([r.file_id])} className="rounded-lg border border-zinc-700 px-2.5 py-1 text-xs hover:border-amber-500/60">Remux</button>
              )}
            </div>
          ))}
          {data && data.items.length === 0 && <p className="py-4 text-sm text-zinc-500">Nothing here.</p>}
          {data && count > data.items.length && <p className="pt-3 text-xs text-zinc-500">Showing {data.items.length} of {count}.</p>}
        </div>
      </section>
      <SubtitleProblems />
    </div>
  )
}

type SubRow = { id: number | null; poster_id: number | null; name: string; detail: string; file?: string; languages?: string[]
  subtitle_id?: number; score?: number; at?: string }
type SubOverview = { counts: Record<string, number>; items: SubRow[]; total: number; paused?: { at: string; why: string } | null }

const SUB_KINDS: { id: string; label: string; hint: string; tone: string }[] = [
  { id: 'muxarr_failed', label: 'Muxarr failed', hint: "Files Muxarr couldn't process. Its error line comes with Muxarr's Webhook notification; the full log shows when Muxarr's appdata is mounted at /muxarr.", tone: 'bg-red-500' },
  { id: 'missing', label: 'Language missing', hint: 'No subtitle at all in a language you keep. Bazarr can search; an approved English one can be translated.', tone: 'bg-red-500' },
  { id: 'poor', label: 'Poor subtitle', hint: 'The best subtitle of a language scores below 75 and none is approved. Try Clean & sync, or a Bazarr search for a better one.', tone: 'bg-orange-500' },
  { id: 'unreadable', label: "Couldn't be read", hint: 'Subtitle files or tracks Curatarr could not read.', tone: 'bg-orange-500' },
  { id: 'proposals', label: 'Proposals to review', hint: "Clean & sync results the automation didn't save on its own, with the reason, and translations waiting for you.", tone: 'bg-amber-500' },
  { id: 'extras', label: 'Extra files', hint: 'External files besides the one that stays per language. Most are removed automatically; the rest wait for an approval.', tone: 'bg-zinc-500' },
  { id: 'embedded', label: 'Embedded to remove', hint: 'Embedded tracks replaced by an approved external file, or waiting for the hard link to go.', tone: 'bg-zinc-500' },
]

/** What the automations couldn't sort out on their own, with the step that helps. */
function SubtitleProblems() {
  const qc = useQueryClient()
  const [params, setParams] = useSearchParams()
  const kind = params.get('sub') ?? 'muxarr_failed'
  const lang = params.get('lang')
  const setKind = (k: string) => { const n = new URLSearchParams(params); n.set('sub', k); n.delete('lang'); setParams(n, { replace: true }) }
  const setLang = (l: string | null) => { const n = new URLSearchParams(params); l ? n.set('lang', l) : n.delete('lang'); setParams(n, { replace: true }) }
  const section = useRef<HTMLElement>(null)
  useEffect(() => { if (params.get('sub')) section.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }, [])  // eslint-disable-line react-hooks/exhaustive-deps
  const wanted = useQuery({ queryKey: ['settings'], queryFn: () => api<{ subtitle_languages?: string[] }>('/settings') })
  const { data } = useQuery({ queryKey: ['items', 'fixes', 'subtitles', kind, lang],
    queryFn: () => api<SubOverview>(`/fixes/subtitles?kind=${kind}${lang ? `&lang=${lang}` : ''}`) })
  const bulk = useMutation({ mutationFn: () => api(`/fixes/subtitles/bazarr?kind=${kind}${lang ? `&lang=${lang}` : ''}`, { method: 'POST' }) })
  const [log, setLog] = useState<string | null>(null)
  const logQ = useQuery({ queryKey: ['muxarr-log', log], enabled: !!log,
    queryFn: () => api<{ available: boolean; found?: boolean; hint?: string; error?: string; state?: string; lines: { at: string; error: boolean; text: string }[] }>(`/muxarr/log?file=${encodeURIComponent(log!)}`) })
  const [done, setDone] = useState<Record<string, string>>({})
  const act = useMutation({
    mutationFn: ({ url, json }: { key: string; url: string; json?: unknown }) => api<{ message?: string; job_id?: number }>(url, { method: 'POST', json: json ?? {} }),
    onSuccess: (res, v) => { setDone((d) => ({ ...d, [v.key]: res?.message ?? 'Started' })); qc.invalidateQueries({ queryKey: ['items', 'fixes', 'subtitles'] }) },
    onError: (e, v) => setDone((d) => ({ ...d, [v.key]: (e as Error).message })),
  })
  const current = SUB_KINDS.find((k) => k.id === kind)!
  const button = (key: string, label: string, url: string, json?: unknown) => (
    done[key] ? <span className="max-w-[14rem] truncate text-xs text-zinc-400" title={done[key]}>{done[key]}</span>
      : <button onClick={() => act.mutate({ key, url, json })} disabled={act.isPending}
        className="rounded-lg border border-zinc-700 px-2.5 py-1 text-xs hover:border-amber-500/60">{label}</button>
  )
  return (
    <section ref={section} id="subtitles" className="mt-6 scroll-mt-4 rounded-xl border border-zinc-800 bg-zinc-900/40 p-4">
      {data?.paused && (
        <div className="mb-3 flex flex-wrap items-center gap-3 rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-200">
          <span>Automatic Clean & sync paused itself: {data.paused.why}. Look at the proposals below, then resume.</span>
          {button('resume', 'Resume', '/subtitles/autofix/resume')}
        </div>
      )}
      <div className="flex items-center gap-2 text-lg font-semibold"><Captions size={18} className="text-amber-400" />Subtitles and tracks</div>
      <p className="mt-1 max-w-3xl text-sm text-zinc-400">What the automations couldn't sort out on their own. Each row has the step that helps.</p>
      <div className="mt-4 grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
        {SUB_KINDS.map((k) => (
          <button key={k.id} onClick={() => { setKind(k.id); setLog(null) }} className={clsx('rounded-xl border p-3 text-left transition',
            kind === k.id ? 'border-amber-500/60 bg-amber-500/10' : 'border-zinc-800 bg-zinc-900/50 hover:border-zinc-600')}>
            <div className="flex items-center gap-2 text-2xl font-semibold tabular-nums"><span className={clsx('h-2 w-2 rounded-full', k.tone)} />{data?.counts[k.id] ?? '…'}</div>
            <div className="mt-1 text-xs text-zinc-400">{k.label}</div>
          </button>
        ))}
      </div>
      <p className="mt-4 text-sm text-zinc-500">{current.hint}</p>
      {(kind === 'missing' || kind === 'poor') && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {[null, ...(wanted.data?.subtitle_languages ?? ['sv', 'en'])].map((l) => (
            <button key={l ?? 'all'} onClick={() => setLang(l)} className={clsx('rounded-full border px-2.5 py-1 text-xs',
              lang === l ? 'border-amber-500/60 bg-amber-500/10 text-amber-200' : 'border-zinc-700 text-zinc-400 hover:border-zinc-500')}>
              {l ? l.toUpperCase() : 'All languages'}
            </button>
          ))}
          {(data?.total ?? 0) > 0 && (
            <button onClick={() => bulk.mutate()} disabled={bulk.isPending || bulk.isSuccess}
              title={kind === 'poor' ? 'The current file is copied aside first; if Bazarr\'s new one scores lower, the old one is put back.' : 'Bazarr downloads the best it finds above its minimum score.'}
              className="ml-auto rounded-lg bg-amber-500 px-3 py-1.5 text-xs font-medium text-zinc-950 hover:bg-amber-400 disabled:opacity-60">
              {bulk.isSuccess ? 'Started – see Activity' : `Search all ${data?.total} in Bazarr`}
            </button>
          )}
        </div>
      )}
      <div className="mt-3 divide-y divide-zinc-800/70">
        {data?.items.map((r, i) => (
          <div key={`${r.id}-${r.file}-${i}`} className="py-2.5">
            <div className="flex items-center gap-3">
              {r.poster_id ? <img src={imageUrl(r.poster_id, 80)} alt="" loading="lazy" className="h-12 w-8 rounded object-cover bg-zinc-800" /> : <span className="h-12 w-8 rounded bg-zinc-800" />}
              <div className="min-w-0 flex-1">
                {r.id ? <Link to={`/item/${r.id}?tab=subtitles`} className="text-sm font-medium hover:text-amber-400">{r.name}</Link> : <span className="text-sm font-medium">{r.name}</span>}
                {r.file && <div className="truncate font-mono text-[11px] text-zinc-500">{r.file}</div>}
                <div className={clsx('text-xs', kind === 'muxarr_failed' ? 'text-red-300' : 'text-zinc-400')}>{r.detail}</div>
              </div>
              <div className="flex shrink-0 items-center gap-2">
                {kind === 'muxarr_failed' && r.file && (
                  <button onClick={() => setLog(log === r.file ? null : r.file!)} className="rounded-lg border border-zinc-700 px-2.5 py-1 text-xs hover:border-zinc-500">
                    {log === r.file ? 'Hide log' : "Muxarr's log"}
                  </button>
                )}
                {kind === 'muxarr_failed' && r.id && button(`mux-${r.id}`, 'Run Muxarr again', `/items/${r.id}/muxarr`)}
                {kind === 'missing' && r.id && r.languages?.map((l) => button(`bz-${r.id}-${l}`, `Search ${l.toUpperCase()} in Bazarr`, `/items/${r.id}/bazarr/search`, { language: l }))}
                {kind === 'poor' && r.subtitle_id && button(`fix-${r.subtitle_id}`, 'Clean & sync', `/subtitles/${r.subtitle_id}/fix`)}
                {kind === 'poor' && r.id && r.languages?.map((l) => button(`bz-${r.id}-${l}`, `Search ${l.toUpperCase()} in Bazarr`, `/items/${r.id}/bazarr/search`, { language: l }))}
                {['proposals', 'extras', 'embedded', 'unreadable'].includes(kind) && r.id && (
                  <Link to={`/item/${r.id}?tab=subtitles`} className="rounded-lg border border-zinc-700 px-2.5 py-1 text-xs hover:border-zinc-500">Open</Link>
                )}
              </div>
            </div>
            {kind === 'muxarr_failed' && log === r.file && (
              <div className="ml-11 mt-2 max-h-80 overflow-auto rounded-lg border border-zinc-800 bg-zinc-950 p-3 font-mono text-[11px] leading-relaxed">
                {!logQ.data ? <span className="text-zinc-500">Reading…</span>
                  : !logQ.data.available ? <span className="text-zinc-400">{logQ.data.hint}</span>
                  : logQ.data.error ? <span className="text-red-300">{logQ.data.error}</span>
                  : !logQ.data.found ? <span className="text-zinc-400">Muxarr has no conversion of this file in its database.</span>
                  : logQ.data.lines.map((l, k) => (
                    <div key={k} className={clsx('whitespace-pre-wrap', l.error ? 'text-red-300' : 'text-zinc-400')}>
                      <span className="text-zinc-600">{l.at?.slice(11, 19)} {l.error ? 'ERR' : 'INF'} </span>{l.text}
                    </div>
                  ))}
              </div>
            )}
          </div>
        ))}
        {data && data.items.length === 0 && <p className="py-4 text-sm text-zinc-500">Nothing here.</p>}
        {data && data.total > data.items.length && <p className="pt-3 text-xs text-zinc-500">Showing {data.items.length} of {data.total}.</p>}
      </div>
    </section>
  )
}


type Damaged = { file_name: string; real_name: string; item_id: number | null; poster_id: number | null; name: string; path: string | null; error: string | null
  status: 'damaged' | 'grabbed' | 'no_release' | 'failed' | 'replaced'; release: string | null; note: string | null; updated_at: string | null }

const DAMAGED_STATUS: Record<Damaged['status'], { label: string; tone: string }> = {
  damaged: { label: 'Damaged', tone: 'bg-red-500/15 text-red-300' },
  failed: { label: 'Replace failed', tone: 'bg-red-500/15 text-red-300' },
  no_release: { label: 'No replacement found', tone: 'bg-zinc-700 text-zinc-300' },
  grabbed: { label: 'Downloading replacement', tone: 'bg-amber-500/15 text-amber-200' },
  replaced: { label: 'Replaced', tone: 'bg-emerald-500/15 text-emerald-300' },
}

/** Files Muxarr found damaged, replaced through Radarr/Sonarr with one button. */
function DamagedFiles() {
  const qc = useQueryClient()
  const { data } = useQuery({ queryKey: ['items', 'fixes', 'damaged'], queryFn: () => api<{ items: Damaged[]; counts: Record<string, number> }>('/fixes/damaged') })
  const done = () => qc.invalidateQueries({ queryKey: ['items', 'fixes'] })
  const replace = useMutation({ mutationFn: (names?: string[]) => api('/fixes/damaged/replace', { method: 'POST', json: { names: names ?? null } }), onSuccess: done })
  const dismiss = useMutation({ mutationFn: (file_name: string) => api('/fixes/damaged/dismiss', { method: 'POST', json: { file_name } }), onSuccess: done })
  const rows = data?.items ?? []
  if (!rows.length) return null
  const todo = rows.filter((r) => ['damaged', 'failed', 'no_release'].includes(r.status) && r.item_id)
  return (
    <section className="mt-6 rounded-xl border border-red-500/30 bg-red-500/5 p-4">
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex items-center gap-2 text-lg font-semibold"><FileWarning size={18} className="text-red-400" />Damaged files</div>
        <span className="text-sm text-zinc-400">{rows.length - (data?.counts.replaced ?? 0)} to sort out{data?.counts.replaced ? ` · ${data.counts.replaced} replaced` : ''}</span>
        {todo.length > 0 && (
          <button onClick={() => confirm(`Replace ${todo.length} damaged files through Radarr/Sonarr? A damaged file is deleted only when a replacement has been found.`) && replace.mutate(undefined)}
            disabled={replace.isPending} className="ml-auto rounded-lg bg-amber-500 px-3 py-1.5 text-sm font-medium text-zinc-950 hover:bg-amber-400 disabled:opacity-60">
            {replace.isSuccess ? 'Started – see Activity' : `Replace all ${todo.length}`}
          </button>
        )}
      </div>
      <p className="mt-1 max-w-3xl text-sm text-zinc-400">
        Muxarr found these files broken. Replace has Radarr/Sonarr search; the release the damaged file came from is skipped, and the
        damaged file is deleted only when a replacement is there. When nothing is found the file stays here for you to find a copy.
      </p>
      <div className="mt-3 divide-y divide-zinc-800/70">
        {rows.map((r) => (
          <div key={r.file_name} className="flex items-center gap-3 py-2.5">
            {r.poster_id ? <img src={imageUrl(r.poster_id, 80)} alt="" loading="lazy" className="h-12 w-8 rounded bg-zinc-800 object-cover" /> : <span className="h-12 w-8 rounded bg-zinc-800" />}
            <div className="min-w-0 flex-1">
              {r.item_id ? <Link to={`/item/${r.item_id}`} className="text-sm font-medium hover:text-amber-400">{r.name}</Link> : <span className="text-sm font-medium">{r.name}</span>}
              <div className="truncate font-mono text-[11px] text-zinc-500">{r.real_name}</div>
              <div className="text-xs text-zinc-400">
                {r.status === 'grabbed' ? <>Downloading <span className="text-zinc-300">{r.release}</span>{r.note ? ` · ${r.note}` : ''}</>
                  : r.note && r.status !== 'replaced' ? r.note : r.error}
              </div>
            </div>
            <span className={clsx('shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium', DAMAGED_STATUS[r.status].tone)}>{DAMAGED_STATUS[r.status].label}</span>
            {['damaged', 'failed', 'no_release'].includes(r.status) && r.item_id && (
              <button onClick={() => replace.mutate([r.file_name])} disabled={replace.isPending}
                className="shrink-0 rounded-lg border border-zinc-700 px-2.5 py-1 text-xs hover:border-amber-500/60">{r.status === 'no_release' ? 'Search again' : 'Replace'}</button>
            )}
            {r.item_id && r.status !== 'replaced' && (
              <Link to={`/item/${r.item_id}?tab=replace`} className="shrink-0 rounded-lg border border-zinc-700 px-2.5 py-1 text-xs hover:border-zinc-500" title="Pick a release yourself">Pick…</Link>
            )}
            {!r.item_id && (
              <span className="shrink-0 text-xs text-amber-300" title="Curatarr can only ask Radarr/Sonarr about titles it knows. Run a library sync, or check that this library is included under Settings → Plex libraries.">
                Not found in the library
              </span>
            )}
            {r.status !== 'grabbed' && (
              <button onClick={() => dismiss.mutate(r.file_name)} title={r.status === 'replaced' ? 'Remove from the list' : "Not damaged after all: remove it from this list"}
                className="shrink-0 text-xs text-zinc-500 hover:text-zinc-200">{r.status === 'replaced' ? 'Clear' : 'Dismiss'}</button>
            )}
          </div>
        ))}
      </div>
    </section>
  )
}
