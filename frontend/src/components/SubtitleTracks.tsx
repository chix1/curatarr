import { Fragment, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import clsx from 'clsx'
import { Check, Download, HardDrive, Languages, Lock, Play, RefreshCcw, Search, Sparkles, Undo2, Unlock, X } from 'lucide-react'
import { api } from '../lib/api'
import { ISSUE_ORDER, ROLE_LABEL, fmtTime, issueText, type BazarrResult, type BazarrStatus, type SubFix, type SubOverview, type SubTrack, type TranslateCandidate } from '../lib/subs'
import { Badge } from './Badges'
import { ScorePill } from './SubtitleGrade'
import { CleanupPanel, EmbeddedPanel } from './SubtitleCleanup'

const sevTone: Record<string, string> = { high: 'text-red-300', medium: 'text-amber-300', low: 'text-zinc-300', info: 'text-zinc-400' }
const tick = (b?: boolean) => (b ? <Check size={14} className="text-emerald-400" /> : null)

export default function SubtitleTracks({ itemId, kind, languages, subLangs }:
  { itemId: number; kind: string; languages: string[]; subLangs?: string[] | string }) {
  const qc = useQueryClient()
  const tracks = useQuery({ queryKey: ['item-subs', itemId], queryFn: () => api<SubTrack[]>(`/items/${itemId}/subtitles`) })
  const ov = useQuery({ queryKey: ['subs-overview'], queryFn: () => api<SubOverview>('/subtitles/overview') })
  const last = useQuery({
    queryKey: ['subs-activity', itemId],
    queryFn: () => api<{ message: string }[]>(`/activity?item_id=${itemId}&source=subtitles&limit=1`),
  })
  const jobsQ = useQuery({ queryKey: ['jobs'], queryFn: () => api<{ id: number; status: string }[]>('/jobs') })
  const isRunning = (id?: number) => !!id && (jobsQ.data ?? []).some((j) => j.id === id && ['queued', 'running', 'paused'].includes(j.status))
  const again = useMutation({ mutationFn: () => api<{ job_id: number }>(`/items/${itemId}/subtitles/analyse`, { method: 'POST' }) })
  const embedded = useMutation({ mutationFn: () => api<{ job_id: number }>(`/items/${itemId}/subtitles/embedded`, { method: 'POST' }) })
  const approve = useMutation({
    mutationFn: ({ id, approved }: { id: number; approved: boolean }) =>
      api<{ lock?: { locked: boolean; error?: string } | null }>(`/subtitles/${id}/approve`, { method: 'POST', json: { approved } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['item-subs', itemId] }); qc.invalidateQueries({ queryKey: ['bazarr', itemId] }) },
  })
  const fixes = useQuery({ queryKey: ['subfix', itemId], queryFn: () => api<SubFix[]>(`/items/${itemId}/subtitles/proposals`) })
  const fix = useMutation({ mutationFn: (id: number) => api<{ job_id: number }>(`/subtitles/${id}/fix`, { method: 'POST' }) })
  const fixAction = useMutation({
    mutationFn: ({ id, action }: { id: number; action: 'apply' | 'reject' | 'undo' }) => api(`/subfix/${id}/${action}`, { method: 'POST' }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['subfix', itemId] }); qc.invalidateQueries({ queryKey: ['item-subs', itemId] }) },
  })
  const fixFor = (id: number) => (fixes.data ?? []).find((f) => f.subtitle_id === id && f.kind !== 'translation')
  const [shown, setShown] = useState<Set<string>>(new Set())
  const [open, setOpen] = useState<Set<number>>(new Set())
  const [cmp, setCmp] = useState<number | null>(null)
  const toggle = (id: number) => setOpen((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n })

  const labels = ov.data?.labels ?? {}
  const all = tracks.data ?? []
  // Winner first in each language slot; the rest of that language follows and is folded away.
  const groupKey = (t: SubTrack) => `${t.item_id}:${t.slot ?? t.language ?? '?'}`
  const order = (t: SubTrack) => (t.role === 'winner' ? 0 : t.role === 'alternative' ? 1 : t.role === 'unread' ? 2 : 3)
  const list = [...all].sort((a, b) => (a.episode_label ?? '').localeCompare(b.episode_label ?? '') || groupKey(a).localeCompare(groupKey(b)) || order(a) - order(b))
  const extras = (key: string) => list.filter((t) => groupKey(t) === key && t.role !== 'winner')
  const unread = list.filter((t) => t.kind === 'embedded' && (t.status === 'embedded' || t.status === 'error')).length
  const analysing = again.isPending || isRunning(again.data?.job_id)
  const reading = embedded.isPending || isRunning(embedded.data?.job_id)
  const isShow = kind === 'show'
  const head = [...(isShow ? ['Episode'] : []), 'Score', 'Language', 'Format', 'Where', 'Forced', 'SDH', 'Default', 'Title / file', 'Findings', '']

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        {last.data?.[0] && <span className="text-xs text-zinc-500">{last.data[0].message}</span>}
        <div className="ml-auto flex flex-wrap gap-2">
          {unread > 0 && (
            <button onClick={() => embedded.mutate()} disabled={reading} title="ffmpeg reads the whole video file once to copy the embedded text subtitles out"
              className="flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-sm text-zinc-200 hover:border-zinc-500">
              <HardDrive size={14} className={clsx(reading && 'animate-pulse')} />{reading ? 'Reading embedded…' : `Read ${unread} embedded`}
            </button>
          )}
          <button onClick={() => again.mutate()} disabled={analysing}
            className="flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-sm text-zinc-200 hover:border-zinc-500">
            <RefreshCcw size={14} className={clsx(analysing && 'animate-spin')} />{analysing ? 'Analysing…' : 'Analyse again'}
          </button>
        </div>
      </div>

      <section className="rounded-xl border border-zinc-800 bg-zinc-900/50">
        <div className="flex items-center justify-between border-b border-zinc-800 px-4 py-2.5">
          <h3 className="text-sm font-semibold text-zinc-200">Subtitles ({list.length})</h3>
          {!isShow && (
            <span className="flex items-center gap-1 text-xs text-zinc-500">Wanted: {languages.map((l) => (
              <Badge key={l} tone={(Array.isArray(subLangs) ? subLangs.includes(l) : subLangs?.includes(`,${l},`)) ? 'good' : 'bad'}>{l}</Badge>))}</span>
          )}
        </div>
        <div className="overflow-x-auto px-4 py-3">
          {list.length === 0 ? (
            <p className="text-sm text-zinc-500">{tracks.isLoading ? 'Loading…' : 'Not analysed yet. "Analyse again" reads the subtitles of this title.'}</p>
          ) : (
            <table className="w-full text-sm">
              <thead className="text-left text-xs uppercase tracking-wide text-zinc-500">
                <tr>{head.map((h, i) => <th key={i} className="pb-1.5 pr-3 font-medium">{h}</th>)}</tr>
              </thead>
              <tbody className="divide-y divide-zinc-800/70">
                {list.map((t) => {
                  const issues = [...t.issues].sort((a, b) => ISSUE_ORDER.indexOf(a.code) - ISSUE_ORDER.indexOf(b.code))
                  const serious = issues.filter((i) => i.severity !== 'info')
                  const lab = (at?: number | null) => `/lab?item=${t.item_id}&sub=${encodeURIComponent(t.kind === 'embedded' ? `${t.media_file_id}:emb:${t.ref}` : `${t.media_file_id}:${t.ref}`)}${at != null ? `&t=${Math.max(0, Math.floor(at - 3))}` : ''}`
                  const canPlay = t.kind === 'external' || t.status === 'ok'
                  const findings = t.status === 'image' ? <span className="text-zinc-500">Image subtitle, not read</span>
                    : t.status === 'embedded' ? <span className="text-zinc-500">Not read yet</span>
                    : t.status === 'error' ? <span className="text-red-300">{t.error}</span>
                    : serious.length ? <span className="text-zinc-300">{serious.slice(0, 2).map((i) => issueText(i, labels)).join(' · ')}{serious.length > 2 ? ` · +${serious.length - 2}` : ''}</span>
                    : <span className="text-emerald-400/80">No problems found</span>
                  const isOpen = open.has(t.id)
                  const key = groupKey(t)
                  const isWinner = t.role === 'winner'
                  if (!isWinner && t.role && !shown.has(key) && list.some((x) => groupKey(x) === key && x.role === 'winner')) return null
                  const more = isWinner ? extras(key) : []
                  const fx = fixFor(t.id)
                  const fixing = fix.isPending && fix.variables === t.id || isRunning(fix.data && fix.variables === t.id ? fix.data.job_id : undefined)
                  const canFix = isWinner && (t.kind === 'external' ? t.status === 'ok' : t.status === 'ok')
                  return (
                    <Fragment key={t.id}>
                      <tr className={clsx(isOpen && 'bg-zinc-900/60', !isWinner && t.role && 'opacity-60')}>
                        {isShow && <td className="py-1.5 pr-3 align-top font-mono text-xs text-zinc-400">{t.episode_label}</td>}
                        <td className="py-1.5 pr-3 align-top"><ScorePill score={t.status === 'ok' ? t.score : null} after={t.score_after} size="sm" /></td>
                        <td className="py-1.5 pr-3 align-top text-zinc-300">{t.language ? t.language_name : <span className="text-red-300">Unknown</span>}</td>
                        <td className="py-1.5 pr-3 align-top text-zinc-300">{t.format_name}</td>
                        <td className="py-1.5 pr-3 align-top">{t.kind === 'external' ? <Badge tone="info">External</Badge> : <span className="text-zinc-300">Embedded</span>}</td>
                        <td className="py-1.5 pr-3 align-top">{tick(t.forced)}</td>
                        <td className="py-1.5 pr-3 align-top">{tick(t.sdh)}</td>
                        <td className="py-1.5 pr-3 align-top">{tick(t.default)}</td>
                        <td className="max-w-[18rem] truncate py-1.5 pr-3 align-top">
                          {t.kind === 'external' ? <span className="font-mono text-xs text-zinc-400" title={t.ref}>{t.ref}</span> : <span className="text-zinc-400">{t.title}</span>}
                        </td>
                        <td className="py-1.5 pr-3 align-top text-xs">
                          {!isWinner && t.role && <div className="text-zinc-400">{ROLE_LABEL[t.role] ?? t.role}{t.same_as_winner != null && t.role === 'alternative' ? ` · ${Math.round(t.same_as_winner * 100)}% same text` : ''}</div>}
                          {findings}
                        </td>
                        <td className="whitespace-nowrap py-1.5 align-top">
                          <div className="flex items-center justify-end gap-3 text-xs">
                            {canFix && !fx && (
                              <button onClick={() => fix.mutate(t.id)} disabled={fixing}
                                title="Run subcleaner, cleanit and ffsubsync on a copy and show what they would change"
                                className="flex items-center gap-1 rounded border border-amber-500/40 px-1.5 py-0.5 text-amber-200 hover:border-amber-400">
                                <Sparkles size={12} className={clsx(fixing && 'animate-pulse')} />{fixing ? 'Working…' : 'Clean & sync'}
                              </button>
                            )}
                            {canFix && (
                              <button onClick={() => setCmp(cmp === t.id ? null : t.id)}
                                title="Show side by side what cleanit's tidy rules and Curatarr's own rules would change. Nothing is saved."
                                className={clsx('hover:text-zinc-100', cmp === t.id ? 'text-zinc-100' : 'text-zinc-400')}>{cmp === t.id ? 'Hide tidy' : 'Compare tidy'}</button>
                            )}
                            {(issues.length > 0 || t.status === 'ok') && (
                              <button onClick={() => toggle(t.id)} className="text-zinc-400 hover:text-zinc-100">{isOpen ? 'Hide' : 'Details'}</button>
                            )}
                            {canPlay && <Link to={lab()} className="flex items-center gap-1 text-zinc-400 hover:text-amber-300"><Play size={12} />Check sync</Link>}
                            {t.approved_at && !t.approved_changed ? (
                              <button onClick={() => approve.mutate({ id: t.id, approved: false })} title={`Approved ${t.approved_at}. Click to remove the approval.`}
                                className="flex items-center gap-1 rounded bg-emerald-500/15 px-1.5 py-0.5 font-semibold text-emerald-300">
                                <Check size={12} />Approved
                              </button>
                            ) : (
                              <button onClick={() => approve.mutate({ id: t.id, approved: true })}
                                title={t.approved_changed ? 'The subtitle changed after it was approved' : 'Mark as checked and good'}
                                className={clsx('flex items-center gap-1 rounded border px-1.5 py-0.5', t.approved_changed ? 'border-amber-500/40 text-amber-300' : 'border-zinc-700 text-zinc-300 hover:border-zinc-500')}>
                                <Check size={12} />{t.approved_changed ? 'Changed – approve again' : 'Approve'}
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                      {isOpen && (
                        <tr className="bg-zinc-900/60">
                          <td colSpan={head.length} className="px-3 pb-3 pt-1">
                            <Details t={t} labels={labels} lab={lab} issues={issues} />
                          </td>
                        </tr>
                      )}
                      {cmp === t.id && (
                        <tr>
                          <td colSpan={head.length} className="px-3 pb-3 pt-1">
                            <TidyCompare subId={t.id} />
                          </td>
                        </tr>
                      )}
                      {fx && (
                        <tr>
                          <td colSpan={head.length} className="px-3 pb-3 pt-1">
                            <Proposal fx={fx} labUrl={`/lab?item=${t.item_id}&sub=${encodeURIComponent(`${t.media_file_id}:prop:${fx.id}`)}`}
                              busy={fixAction.isPending} onAction={(action) => fixAction.mutate({ id: fx.id, action })}
                              onRedo={() => fix.mutate(t.id)} />
                          </td>
                        </tr>
                      )}
                      {more.length > 0 && (
                        <tr>
                          <td colSpan={head.length} className="pb-1.5 pl-3">
                            <button onClick={() => setShown((sh) => { const n = new Set(sh); if (n.has(key)) n.delete(key); else n.add(key); return n })}
                              className="text-xs text-zinc-500 hover:text-zinc-200">
                              {shown.has(key) ? 'Hide the others' : `${more.length} more ${t.language_name ?? ''}: ${summarise(more)}`}
                            </button>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          )}
        </div>
      </section>
      {approve.data?.lock?.error && <p className="text-sm text-amber-300">Approved, but Bazarr could not be locked: {approve.data.lock.error}</p>}

      {!isShow && (
        <TranslatePanel itemId={itemId} fixes={(fixes.data ?? []).filter((f) => f.kind === 'translation')}
          mediaFileOf={(subId) => (tracks.data ?? []).find((x) => x.id === subId)?.media_file_id}
          busy={fixAction.isPending} onAction={(id, action) => fixAction.mutate({ id, action })} />
      )}
      {!isShow && <CleanupPanel itemId={itemId} />}
      {!isShow && <EmbeddedPanel itemId={itemId} />}
      <BazarrPanel itemId={itemId} seriesOnly={isShow} />
    </div>
  )
}

/** Translate an approved English subtitle into a missing or poor language with Lingarr. Each one is
 *  started by hand, after seeing how much text goes to the paid service; the result is a proposal. */
function TranslatePanel({ itemId, fixes, mediaFileOf, busy, onAction }: {
  itemId: number; fixes: SubFix[]; mediaFileOf: (subId: number) => number | undefined
  busy: boolean; onAction: (id: number, action: 'apply' | 'reject' | 'undo') => void
}) {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['translate', itemId], queryFn: () => api<{ candidates: TranslateCandidate[]; configured: boolean }>(`/items/${itemId}/subtitles/translate`) })
  const [asking, setAsking] = useState<string | null>(null)
  const start = useMutation({
    mutationFn: (c: TranslateCandidate) => api<{ job_id: number }>(`/items/${itemId}/subtitles/translate`, { method: 'POST', json: { source_id: c.source_id, target: c.target } }),
    onSuccess: () => { setAsking(null); qc.invalidateQueries({ queryKey: ['jobs'] }) },
  })
  const jobsQ = useQuery({ queryKey: ['jobs'], queryFn: () => api<{ id: number; kind: string; status: string }[]>('/jobs') })
  const running = (target: string) => (jobsQ.data ?? []).some((j) => j.kind === `translate:${itemId}:${target}` && ['queued', 'running'].includes(j.status))
  const cands = q.data?.candidates ?? []
  if (!cands.length && !fixes.length) return null
  return (
    <section className="space-y-3">
      {cands.filter((c) => !fixes.some((f) => f.language === c.target && f.status === 'pending')).map((c) => (
        <div key={c.target} className="flex flex-wrap items-center gap-3 rounded-xl border border-indigo-500/30 bg-indigo-500/5 px-4 py-3 text-sm">
          <Languages size={16} className="text-indigo-300" />
          <span className="text-zinc-200">{c.target_name} {c.why === 'missing' ? 'is missing' : `${c.why}`}</span>
          <span className="text-xs text-zinc-500">The approved {c.source_name} ({c.source_ref}) can be translated with Lingarr · {c.lines} lines, {c.chars.toLocaleString('sv-SE')} characters</span>
          <div className="ml-auto flex items-center gap-2 text-xs">
            {!q.data?.configured ? <span className="text-zinc-500">Add Lingarr under Settings → Connections</span>
              : running(c.target) ? <span className="animate-pulse text-indigo-200">Translating…</span>
              : asking === c.target ? (
                <>
                  <span className="text-zinc-300">Send {c.lines} lines to the service Lingarr uses?</span>
                  <button onClick={() => setAsking(null)} className="rounded border border-zinc-700 px-2 py-1 text-zinc-300 hover:border-zinc-500">Cancel</button>
                  <button onClick={() => start.mutate(c)} disabled={start.isPending} className="rounded bg-indigo-400 px-2.5 py-1 font-medium text-zinc-950 hover:bg-indigo-300">Translate</button>
                </>
              ) : (
                <button onClick={() => setAsking(c.target)} className="flex items-center gap-1 rounded border border-indigo-400/50 px-2 py-1 text-indigo-200 hover:border-indigo-300">
                  <Languages size={12} />Translate to {c.target_name}
                </button>
              )}
          </div>
          {start.error && <p className="w-full text-xs text-red-300">{String((start.error as Error).message)}</p>}
        </div>
      ))}
      {fixes.map((fx) => {
        const file = mediaFileOf(fx.subtitle_id)
        return (
          <Proposal key={fx.id} fx={fx} labUrl={`/lab?item=${itemId}&sub=${encodeURIComponent(`${file}:prop:${fx.id}`)}`}
            busy={busy} onAction={(action) => onAction(fx.id, action)}
            onRedo={() => { const c = cands.find((x) => x.target === fx.language); if (c) setAsking(c.target) }} />
        )
      })}
    </section>
  )
}

function Details({ t, labels, lab, issues }: { t: SubTrack; labels: Record<string, string>; lab: (at?: number | null) => string; issues: SubTrack['issues'] }) {
  const m = t.metrics
  return (
    <div className="space-y-2">
      <div className="text-xs text-zinc-500">
        {[m.cues != null && `${m.cues} lines`, m.words != null && `${m.words} words`, m.unknown_pct != null && `${m.unknown_pct}% words not in the word list`,
          t.encoding, m.last != null && `last line at ${fmtTime(m.last as number)}`, t.analysed_at && `read ${t.analysed_at}`].filter(Boolean).join(' · ')}
      </div>
      {issues.map((i) => (
        <div key={i.code} className="text-sm">
          <div className={clsx('flex items-center gap-2', sevTone[i.severity])}>
            {issueText(i, labels)}
            {i.auto && <span className="rounded bg-emerald-500/10 px-1.5 text-[10px] font-semibold uppercase text-emerald-300">fixable automatically</span>}
            {i.code === 'unknown_words' && <span className="text-xs text-zinc-500">(names and made-up words count too; does not lower the score)</span>}
          </div>
          {i.words && i.words.length > 0 && <div className="mt-0.5 text-xs text-zinc-500">{i.words.slice(0, 12).join(', ')}</div>}
          {i.examples.length > 0 && (
            <div className="mt-1 space-y-0.5">
              {i.examples.map((e, k) => (
                <div key={k} className="flex gap-3 text-xs">
                  {e.t != null ? <Link to={lab(e.t)} className="w-16 shrink-0 font-mono text-zinc-500 hover:text-amber-300">{fmtTime(e.t)}</Link> : <span className="w-16 shrink-0" />}
                  <span className="whitespace-pre-line text-zinc-300"><Marked text={e.text} words={e.hl} /></span>
                </div>
              ))}
            </div>
          )}
        </div>
      ))}
    </div>
  )
}

/** Old and new line with only the characters that differ marked: red what goes, green what comes. */
/** Character-level differences (longest common subsequence), so several small changes on one
 *  line are each marked on their own. Spaces are shown as ␣ where they were added or removed. */
function charDiff(a: string, b: string): { op: '=' | '-' | '+'; s: string }[] {
  if (a.length * b.length > 250_000) return [{ op: '-', s: a }, { op: '+', s: b }]
  const n = a.length, m = b.length
  const L = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1))
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
    L[i][j] = a[i] === b[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1])
  const out: { op: '=' | '-' | '+'; s: string }[] = []
  const push = (op: '=' | '-' | '+', c: string) => {
    const last = out[out.length - 1]
    if (last && last.op === op) last.s += c
    else out.push({ op, s: c })
  }
  let i = 0, j = 0
  while (i < n && j < m) {
    if (a[i] === b[j]) { push('=', a[i]); i++; j++ }
    else if (L[i + 1][j] >= L[i][j + 1]) { push('-', a[i]); i++ }
    else { push('+', b[j]); j++ }
  }
  while (i < n) push('-', a[i++])
  while (j < m) push('+', b[j++])
  return out
}

function CharDiff({ a, b }: { a: string; b: string }) {
  const show = (t: string) => t.replace(/ /g, '␣')
  return (
    <>
      {charDiff(a, b).map((p, k) => p.op === '=' ? <Fragment key={k}>{p.s}</Fragment>
        : p.op === '-' ? <span key={k} className="rounded bg-red-500/30 text-red-100 line-through decoration-red-300/60">{show(p.s)}</span>
        : <span key={k} className="rounded bg-emerald-500/30 text-emerald-100">{show(p.s)}</span>)}
    </>
  )
}

function summarise(rows: SubTrack[]): string {
  const c: Record<string, number> = {}
  rows.forEach((r) => { const l = (ROLE_LABEL[r.role ?? ''] ?? r.role ?? '').toLowerCase(); c[l] = (c[l] ?? 0) + 1 })
  return Object.entries(c).map(([l, n]) => (n > 1 ? `${n}× ${l}` : l)).join(', ')
}

function Proposal({ fx, labUrl, busy, onAction, onRedo }:
  { fx: SubFix; labUrl: string; busy: boolean; onAction: (a: 'apply' | 'reject' | 'undo') => void; onRedo: () => void }) {
  const [all, setAll] = useState(false)
  const shown = all ? fx.changes : fx.changes.slice(0, 12)
  const pending = fx.status === 'pending'
  return (
    <div className={clsx('rounded-lg border p-3', pending ? 'border-amber-500/30 bg-amber-500/5' : 'border-emerald-500/30 bg-emerald-500/5')}>
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <span className={pending ? 'font-medium text-amber-200' : 'font-medium text-emerald-300'}>
          {pending ? (fx.kind === 'translation' ? `Translation to ${(fx.language ?? '').toUpperCase()}` : 'Proposal') : `Saved as ${fx.target_name}`}
        </span>
        {fx.score_before != null && fx.score_after != null && <span className="text-xs text-zinc-400">score {fx.score_before} → {fx.score_after}</span>}
        {fx.message && <span className="text-xs text-zinc-400">{fx.message}</span>}
        {pending && fx.review && <span className="text-xs text-amber-300/90">Not saved automatically: {fx.review}</span>}
        <div className="ml-auto flex items-center gap-2 text-xs">
          {pending ? (
            <>
              <Link to={labUrl} className="flex items-center gap-1 rounded border border-zinc-700 px-2 py-1 text-zinc-300 hover:border-zinc-500"><Play size={12} />Check in lab</Link>
              <button onClick={() => onAction('reject')} disabled={busy} className="flex items-center gap-1 rounded border border-zinc-700 px-2 py-1 text-zinc-300 hover:border-zinc-500"><X size={12} />Discard</button>
              <button onClick={() => onAction('apply')} disabled={busy} className="flex items-center gap-1 rounded bg-amber-500 px-2.5 py-1 font-medium text-zinc-950 hover:bg-amber-400">
                <Check size={12} />Save {fx.target_name}
              </button>
            </>
          ) : (
            <>
              <button onClick={onRedo} className="flex items-center gap-1 rounded border border-zinc-700 px-2 py-1 text-zinc-300 hover:border-zinc-500"><Sparkles size={12} />Run again</button>
              <button onClick={() => onAction('undo')} disabled={busy} className="flex items-center gap-1 rounded border border-zinc-700 px-2 py-1 text-zinc-300 hover:border-zinc-500"><Undo2 size={12} />Undo</button>
            </>
          )}
        </div>
      </div>
      <div className="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-xs">
        {fx.steps.map((st, i) => (
          <span key={i} className="text-zinc-400">
            <span className="font-medium text-zinc-200">{st.tool}</span>{' '}
            {st.tool === 'lingarr' ? <span>{st.what} ({st.source}), {st.changed} lines{st.missing ? <span className="text-amber-300">, {st.missing} came back empty</span> : null}</span>
              : st.skipped ? <span className="text-zinc-500">skipped: {st.skipped}</span>
              : st.error ? <span className="text-red-300">failed</span>
              : st.tool === 'alass' ? (st.applied ? (
                <span className="text-amber-200">
                  in {st.sections?.length} parts:{' '}
                  {st.sections?.map((x, k) => (
                    <Fragment key={k}>
                      {k > 0 && ' · '}
                      <Link to={`${labUrl}&t=${Math.max(0, Math.floor(x.from) - 5)}`} className="underline decoration-amber-200/40 hover:text-amber-100"
                        title="Check this part in the lab">{fmtTime(x.from)}–{fmtTime(x.to)}</Link> {x.delta > 0 ? '+' : ''}{x.delta} s
                    </Fragment>
                  ))}
                </span>
              ) : <span>{st.note}</span>)
              : st.tool === 'ffsubsync' ? (st.applied ? <span className="text-amber-200">moved {st.offset} s{st.scale && st.scale !== 1 ? `, framerate ×${st.scale}` : ''} to match the {st.reference}</span>
                : <span>{st.note ?? `in sync with the ${st.reference}`}{st.offset ? ` (${st.offset} s)` : ''}</span>)
              : `${st.changed ?? 0} line${st.changed === 1 ? '' : 's'}`}
          </span>
        ))}
      </div>
      {fx.changes.length > 0 && (
        <div className="mt-2 space-y-0.5 text-xs">
          {shown.map((c, i) => (
            <div key={i} className="grid grid-cols-[4rem_minmax(0,1fr)] gap-3">
              <span className="font-mono text-zinc-500">{fmtTime(c.t)}</span>
              <span className="text-zinc-300">
                {fx.kind === 'translation' ? (
                  <span className="grid grid-cols-2 gap-4">
                    <span className="whitespace-pre-wrap text-zinc-500">{c.old}</span>
                    <span className="whitespace-pre-wrap text-zinc-200">{c.new}</span>
                  </span>
                ) : c.old != null && c.new != null ? <CharDiff a={c.old} b={c.new} />
                  : c.old != null ? <><span className="rounded bg-red-500/20 text-red-200">{c.old}</span><span className="ml-2 text-zinc-500">removed</span></>
                  : <><span className="rounded bg-emerald-500/20 text-emerald-200">{c.new}</span><span className="ml-2 text-zinc-500">added</span></>}
              </span>
            </div>
          ))}
          {fx.changes.length > 12 && (
            <button onClick={() => setAll(!all)} className="text-zinc-500 hover:text-zinc-200">{all ? 'Show fewer' : `Show all ${fx.changes.length} ${fx.kind === 'translation' ? 'lines' : 'changes'}`}</button>
          )}
        </div>
      )}
    </div>
  )
}

type TidyRow = { t: number; original: string | null; cleanit: string | null; curatarr: string | null; cleanit_rules: string[]; curatarr_rules: string[]; same: boolean }
type TidyResult = { language: string; summary: { lines: number; differ: number; cleanit?: { changed?: number; error?: string }; curatarr?: { changed?: number; error?: string } }; rows: TidyRow[] }
type TidyFilter = 'differ' | 'all' | 'cleanit' | 'curatarr'

/** cleanit's own tidy rules next to Curatarr's rule set, run on the same copy. Nothing is saved. */
function TidyCompare({ subId }: { subId: number }) {
  const q = useQuery({ queryKey: ['tidy-compare', subId], queryFn: () => api<TidyResult>(`/subtitles/${subId}/tidy-compare`), staleTime: 0, gcTime: 0 })
  const [filter, setFilter] = useState<TidyFilter>('differ')
  const [all, setAll] = useState(false)
  if (q.isLoading) return <div className="text-xs text-zinc-400">Running both rule sets…</div>
  if (q.error || !q.data) return <div className="text-xs text-red-300">{String((q.error as Error)?.message ?? 'Failed')}</div>
  const d = q.data
  const rows = d.rows.filter((r) => filter === 'all' ? true : filter === 'differ' ? !r.same
    : filter === 'cleanit' ? r.cleanit != null && r.curatarr == null : r.curatarr != null && r.cleanit == null)
  const shown = all ? rows : rows.slice(0, 40)
  const only = (a: string | null, b: string | null) => d.rows.filter((r) => r[a as 'cleanit'] != null && r[b as 'cleanit'] == null).length
  const chips: [TidyFilter, string, number][] = [
    ['differ', 'Different result', d.summary.differ], ['all', 'All changes', d.rows.length],
    ['cleanit', 'Only cleanit', only('cleanit', 'curatarr')], ['curatarr', 'Only Curatarr', only('curatarr', 'cleanit')],
  ]
  const cell = (orig: string | null, val: string | null, rules: string[]) => val == null
    ? <span className="text-zinc-600">unchanged</span>
    : (
      <>
        <div className="whitespace-pre-wrap text-zinc-300">{val === '' ? <span className="text-red-300">line removed</span> : orig != null ? <CharDiff a={orig} b={val} /> : val}</div>
        {rules.length > 0 && <div className="mt-0.5 font-mono text-[10px] text-zinc-500">{rules.join(' · ')}</div>}
      </>
    )
  const err = (v?: { error?: string }) => v?.error && <span className="text-red-300">failed</span>
  return (
    <div className="rounded-lg border border-zinc-700 bg-zinc-900/60 p-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
        <span className="font-medium text-zinc-200">Tidy-up comparison</span>
        <span className="text-xs text-zinc-400">{d.summary.lines} lines · cleanit tidy {err(d.summary.cleanit) ?? `${d.summary.cleanit?.changed ?? 0} changed`} · Curatarr {err(d.summary.curatarr) ?? `${d.summary.curatarr?.changed ?? 0} changed`} · nothing is saved</span>
        <button onClick={() => q.refetch()} className="ml-auto flex items-center gap-1 text-xs text-zinc-400 hover:text-zinc-100"><RefreshCcw size={12} />Run again</button>
      </div>
      <div className="mt-2 flex flex-wrap gap-1.5 text-xs">
        {chips.map(([k, label, n]) => (
          <button key={k} onClick={() => { setFilter(k); setAll(false) }}
            className={clsx('rounded-full border px-2 py-0.5', filter === k ? 'border-amber-400 text-amber-200' : 'border-zinc-700 text-zinc-400 hover:border-zinc-500')}>
            {label} {n}
          </button>
        ))}
      </div>
      {rows.length === 0 ? <div className="mt-2 text-xs text-zinc-500">Nothing here.</div> : (
        <table className="mt-2 w-full table-fixed text-xs">
          <thead>
            <tr className="text-left text-zinc-500">
              <th className="w-16 pb-1 font-normal">Time</th>
              <th className="pb-1 font-normal">Original</th>
              <th className="pb-1 font-normal">cleanit tidy</th>
              <th className="pb-1 font-normal">Curatarr</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((r, i) => (
              <tr key={i} className="border-t border-zinc-800 align-top">
                <td className="py-1 pr-2 font-mono text-zinc-500">{fmtTime(r.t)}</td>
                <td className="whitespace-pre-wrap py-1 pr-3 text-zinc-400">{r.original ?? <span className="text-zinc-600">(new line)</span>}</td>
                <td className="py-1 pr-3">{cell(r.original, r.cleanit, r.cleanit_rules)}</td>
                <td className="py-1">{cell(r.original, r.curatarr, r.curatarr_rules)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {rows.length > 40 && (
        <button onClick={() => setAll(!all)} className="mt-1 text-xs text-zinc-500 hover:text-zinc-200">{all ? 'Show fewer' : `Show all ${rows.length}`}</button>
      )}
    </div>
  )
}

/** The line with the words in question marked, so they can be judged in context. */
function Marked({ text, words }: { text: string; words?: string[] }) {
  if (!words?.length) return <>{text}</>
  const esc = words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
  const re = new RegExp(`(?<![\\p{L}])(${esc.join('|')})(?![\\p{L}])`, 'giu')
  const parts = text.split(re)
  return <>{parts.map((p, i) => (i % 2 === 1 ? <mark key={i} className="rounded bg-amber-500/25 px-0.5 text-amber-100">{p}</mark> : p))}</>
}

const stateTone: Record<string, string> = {
  locked: 'text-emerald-300', complete: 'text-emerald-300', lock_lost: 'text-red-300', upgradable: 'text-amber-300',
  wanted: 'text-amber-300', unmanaged: 'text-zinc-400',
}

function BazarrPanel({ itemId, seriesOnly }: { itemId: number; seriesOnly?: boolean }) {
  const qc = useQueryClient()
  const conns = useQuery({ queryKey: ['connections'], queryFn: () => api<{ kind: string }[]>('/connections') })
  const has = (conns.data ?? []).some((c) => c.kind === 'bazarr')
  const st = useQuery({ queryKey: ['bazarr', itemId], enabled: has, retry: false, queryFn: () => api<BazarrStatus>(`/items/${itemId}/bazarr`) })
  const refresh = () => { qc.invalidateQueries({ queryKey: ['bazarr', itemId] }); qc.invalidateQueries({ queryKey: ['item-subs', itemId] }) }
  const lock = useMutation({ mutationFn: (locked: boolean) => api(`/items/${itemId}/bazarr/lock`, { method: 'POST', json: { locked } }), onSuccess: refresh })
  const auto = useMutation({
    mutationFn: (language: string) => api<{ replaced: boolean; message: string }>(`/items/${itemId}/bazarr/search`, { method: 'POST', json: { language } }),
    onSuccess: refresh,
  })
  const manual = useMutation({ mutationFn: () => api<{ results: BazarrResult[] }>(`/items/${itemId}/bazarr/manual`) })
  const grab = useMutation({
    mutationFn: (r: BazarrResult) => api(`/items/${itemId}/bazarr/manual`, { method: 'POST', json: r }),
    onSuccess: refresh,
  })
  if (!has) return null
  const s = st.data
  const locked = s?.state === 'locked'
  const langs = [...new Set((s?.profile_languages?.length ? s.profile_languages : ['SV', 'EN']).map((l) => l.split(' ')[0].toLowerCase()))]

  return (
    <section className="rounded-xl border border-zinc-800 bg-zinc-900/50">
      <div className="flex flex-wrap items-center gap-3 border-b border-zinc-800 px-4 py-2.5">
        <h3 className="text-sm font-semibold text-zinc-200">Bazarr</h3>
        {s?.known && <span className={clsx('text-sm', stateTone[s.state ?? ''])}>{s.why}</span>}
        {s && !s.known && <span className="text-sm text-zinc-400">{s.reason}</span>}
        {st.isError && <span className="text-sm text-zinc-500">{(st.error as Error).message}</span>}
        {s?.known && (
          <button onClick={() => lock.mutate(!locked)} disabled={lock.isPending}
            className={clsx('ml-auto flex items-center gap-1.5 rounded-lg border px-3 py-1 text-sm',
              locked ? 'border-zinc-700 text-zinc-300 hover:border-zinc-500' : 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200 hover:border-emerald-400')}>
            {locked ? <><Unlock size={14} />Unlock</> : <><Lock size={14} />{s.kind === 'movie' ? 'Lock in Bazarr' : 'Lock series in Bazarr'}</>}
          </button>
        )}
      </div>
      {s?.known && (
        <div className="space-y-3 px-4 py-3 text-sm">
          <div className="flex flex-wrap items-center gap-x-6 gap-y-1 text-xs text-zinc-500">
            <span>Profile: <span className="text-zinc-300">{s.profile?.name ?? (s.lock ? 'none (locked)' : 'none')}</span></span>
            {!!s.profile_languages?.length && <span>Languages: <span className="text-zinc-300">{s.profile_languages.join(', ')}</span></span>}
            {s.kind !== 'movie' && <span>Locks and profiles apply to the whole series{s.series_title ? ` (${s.series_title})` : ''}.</span>}
          </div>

          {!seriesOnly && (locked ? (
            <p className="text-xs text-zinc-500">Unlock to let Bazarr search; it needs the language profile to know what to look for.</p>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              {langs.map((l) => (
                <button key={l} onClick={() => auto.mutate(l)} disabled={auto.isPending}
                  title="Bazarr picks the best result for this language and replaces the current subtitle"
                  className="flex items-center gap-1.5 rounded-lg border border-zinc-700 px-3 py-1 text-zinc-200 hover:border-zinc-500">
                  <Search size={13} />Automatic {l.toUpperCase()}
                </button>
              ))}
              <button onClick={() => manual.mutate()} disabled={manual.isPending}
                className="flex items-center gap-1.5 rounded-lg border border-zinc-700 px-3 py-1 text-zinc-200 hover:border-zinc-500">
                <Search size={13} />{manual.isPending ? 'Searching providers…' : 'Manual search'}
              </button>
              {auto.isPending && <span className="text-xs text-zinc-500">Bazarr is searching…</span>}
              {auto.data && <span className={clsx('text-xs', auto.data.replaced ? 'text-emerald-300' : 'text-zinc-400')}>{auto.data.message}</span>}
              {(auto.error || manual.error) && <span className="text-xs text-red-300">{((auto.error || manual.error) as Error).message}</span>}
            </div>
          ))}

          {manual.data && (
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="text-left uppercase tracking-wide text-zinc-500">
                  <tr><th className="pb-1 pr-3">Score</th><th className="pr-3">Lang</th><th className="pr-3">Provider</th><th className="pr-3">Release</th><th className="pr-3">Matches</th><th className="pr-3">Doesn't match</th><th /></tr>
                </thead>
                <tbody className="divide-y divide-zinc-800/70">
                  {manual.data.results.map((r, i) => (
                    <tr key={i}>
                      <td className="py-1.5 pr-3"><ScorePill score={r.score} size="sm" /></td>
                      <td className="pr-3 text-zinc-300">{r.language.toUpperCase()}{r.hi ? ' HI' : ''}{r.forced ? ' forced' : ''}</td>
                      <td className="pr-3 text-zinc-300">{r.provider}</td>
                      <td className="max-w-[20rem] truncate pr-3 font-mono text-zinc-400" title={r.release_info.join('\n')}>{r.release_info[0]}</td>
                      <td className="pr-3 text-emerald-300/80">{r.matches.join(', ')}</td>
                      <td className="pr-3 text-red-300/80">{r.dont_matches.join(', ')}</td>
                      <td className="text-right">
                        <button onClick={() => grab.mutate(r)} disabled={grab.isPending}
                          className="flex items-center gap-1 rounded border border-zinc-700 px-2 py-0.5 text-zinc-200 hover:border-zinc-500">
                          <Download size={12} />Download
                        </button>
                      </td>
                    </tr>
                  ))}
                  {manual.data.results.length === 0 && <tr><td colSpan={7} className="py-2 text-zinc-500">Bazarr's providers found nothing.</td></tr>}
                </tbody>
              </table>
              {grab.isSuccess && <p className="mt-1 text-xs text-emerald-300">Downloaded. Curatarr reads it at the next analysis.</p>}
            </div>
          )}

          {!!s.history?.length && (
            <div>
              <div className="mb-1 text-xs uppercase tracking-wide text-zinc-500">History</div>
              <div className="space-y-0.5 text-xs">
                {s.history.slice(0, 5).map((h, i) => (
                  <div key={i} className="flex gap-3">
                    <span className="w-32 shrink-0 font-mono text-zinc-500">{h.when}</span>
                    <span className="text-zinc-300">{h.action} {h.language}{h.provider ? ` · ${h.provider}` : ''}{h.score ? ` · ${h.score}` : ''}</span>
                    {h.upgradable && <span className="text-amber-300">may be upgraded</span>}
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  )
}
