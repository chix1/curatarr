import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, Cpu, Loader2, Play, RotateCcw, Square, X } from 'lucide-react'
import clsx from 'clsx'
import { api, formatBytes, timeAgo, type Job } from '../lib/api'
import { ModePicker } from './Replace'

type Snap = { size: number; codec?: string; width?: number; height?: number; pix_fmt?: string; bitrate?: number; video_bitrate?: number; gb_per_hour?: number }
type Clip = { part: number; at: number | null; orig: number; av1: number }
type TestSet = { encoder: string; preset: number | string | null; vmaf: number; min_saving_pct: number; accuracy: string }
type TestRun = { id: number; at: string; settings: TestSet; ok: boolean; crf?: number | null; vmaf?: number | null; new_size?: number | null
  percent?: number | null; encode_seconds?: number | null; test_seconds?: number | null; note?: string | null; drop_dynamic: boolean
  current: boolean; clips: Clip[] }
type FileRow = {
  file_id: number; item_id: number; name: string; season: number | null; episode: number | null; episode_title?: string | null
  size: number; duration: number; codec?: string; width?: number; height?: number; bits?: number; hdr?: string | null
  bpp?: number | null; gb_per_hour?: number | null; video_bitrate?: number | null; why_not?: string | null
  hdr_choice?: string | null; hdr_result?: string | null; dv_profile?: number | null; drop_dynamic?: boolean
  status?: string | null; note?: string | null; crf?: number | null; quality?: { metric: string; mean: number; bar: number; encoder?: string } | null
  estimate?: number | null; predicted_seconds?: number | null; attempts: { crf: number; vmaf: number; percent: number }[]
  test_seconds?: number | null; encode_seconds?: number | null; encoder?: string | null
  before?: Snap | null; after?: Snap | null; done_at?: string | null; can_undo: boolean; clips: Clip[]
  test_id?: number | null; settings?: TestSet | null; tests: TestRun[]
}
type Data = {
  kind: string; title: string; files: FileRow[]; seasons: number[]; general: boolean; mode: 'on' | 'off' | null
  season_modes: Record<string, 'on' | 'off'>; encoders: Record<string, string>
  settings: { encoder: string; vmaf: number; min_saving_pct: number; preset: number; keep_days: number }; gpu_hdr10?: boolean | null
  qsv_presets: string[]
  totals: { files: number; size: number; eligible: number; tested: number; estimate_saving: number; done: number; saved: number }
}
type Gpu = { ok: boolean; message: string; steps?: { label: string; ok: boolean; detail: string }[] }

const STATUS: Record<string, [string, string]> = {
  tested: ['Tested – can shrink', 'bg-amber-500/15 text-amber-200'], approved: ['Shrinks tonight', 'bg-indigo-500/15 text-indigo-200'],
  encoding: ['Encoding', 'bg-sky-500/15 text-sky-200'], done: ['Shrunk', 'bg-emerald-500/15 text-emerald-300'],
  failed: ['Failed', 'bg-red-500/15 text-red-300'], unsuitable: ['Not worth it', 'bg-zinc-800 text-zinc-400'],
  undone: ['Undone', 'bg-zinc-800 text-zinc-400'], skipped: ['Skipped', 'bg-zinc-800 text-zinc-400'],
}
const mbit = (b?: number | null) => (b ? `${(b / 1e6).toFixed(1)} Mbit/s` : '–')
const dur = (s?: number | null) => (s == null ? '–' : s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`)
const pct = (a?: number | null, b?: number | null) => (a && b ? `${Math.round((1 - b / a) * 100)} %` : '–')
const res = (w?: number, h?: number) => (h ? (h >= 2000 ? '2160p' : h >= 1000 ? '1080p' : h >= 700 ? '720p' : `${h}p`) : '?') + (w ? '' : '')
const label = (f: FileRow) => f.episode != null ? `S${String(f.season ?? 0).padStart(2, '0')}E${String(f.episode).padStart(2, '0')}${f.episode_title ? ` · ${f.episode_title}` : ''}` : f.name

const SVT_PRESETS: [number, string][] = [
  [3, 'Slowest – smallest file'], [4, 'Very slow – very small file'], [5, 'Slower – smaller file'],
  [6, 'Slow – small file (Curatarr’s default)'], [7, 'Medium-slow'], [8, 'Medium (ab-av1’s default)'],
  [9, 'Fast – a little bigger file'], [10, 'Faster – bigger file'], [12, 'Fastest – biggest file, for trying things out'],
]
const QSV_LABELS: Record<string, string> = {
  '': 'The GPU’s own default', veryslow: 'Slowest – smallest file', slower: 'Slower – smaller file', slow: 'Slow – small file',
  medium: 'Medium', fast: 'Fast – a little bigger file', faster: 'Faster – bigger file', veryfast: 'Fastest – biggest file',
}
const VMAF_LABELS: [number, string][] = [
  [93, '93 – small differences can show in demanding scenes'], [94, '94 – very close'],
  [95, '95 – practically impossible to tell apart (ab-av1’s default)'], [96, '96 – extremely close, bigger file'], [97, '97 – nearly identical, much bigger file'],
]
const ACC_LABELS: Record<string, [string, string]> = {
  quick: ['Quick', '4 samples of 10 s – the fastest test, but may miss demanding scenes'],
  normal: ['Normal', 'one 20 s sample per 12 minutes (ab-av1’s default) – a 2-hour film gets 10'],
  thorough: ['Thorough', 'one 20 s sample per 6 minutes – a 2-hour film gets 20; the test takes about twice as long'],
}
const presetText = (t: TestSet) => t.encoder === 'av1_qsv' ? `GPU, ${(QSV_LABELS[String(t.preset ?? '')] ?? String(t.preset)).split(' –')[0].toLowerCase()}`
  : `CPU preset ${t.preset} (${(SVT_PRESETS.find(([n]) => n === Number(t.preset))?.[1] ?? '').split(' –')[0].split(' (')[0].toLowerCase()})`
const describe = (t: TestSet) => `${presetText(t)} · VMAF at least ${t.vmaf} · at least ${t.min_saving_pct} % smaller · ${ACC_LABELS[t.accuracy]?.[0].toLowerCase() ?? t.accuracy} test`

function TestPanel({ value, onChange, qsv }: { value: TestSet; onChange: (t: TestSet) => void; qsv: string[] }) {
  const set = (patch: Partial<TestSet>) => onChange({ ...value, ...patch })
  const sel = 'w-full rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1 text-sm text-zinc-100'
  const small = 'rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1 text-sm text-zinc-100'
  return (
    <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 text-sm">
      <div className="mb-3 font-medium text-zinc-200">Test settings</div>
      <div className="grid min-w-0 gap-4 md:grid-cols-2 xl:grid-cols-4 [&>label]:min-w-0">
        <label className="space-y-1">
          <div className="text-xs text-zinc-500">Encode with</div>
          <select className={sel} value={value.encoder} onChange={(e) => set({ encoder: e.target.value, preset: e.target.value === 'av1_qsv' ? null : 6 })}>
            <option value="libsvtav1">CPU (SVT-AV1) – smallest files, slow</option>
            <option value="av1_qsv">Intel GPU (Quick Sync) – many times faster</option>
          </select>
        </label>
        <label className="space-y-1">
          <div className="text-xs text-zinc-500">Speed against file size (preset)</div>
          {value.encoder === 'av1_qsv' ? (
            <select className={sel} value={String(value.preset ?? '')} onChange={(e) => set({ preset: e.target.value || null })}>
              {['', ...qsv].map((p) => <option key={p} value={p}>{QSV_LABELS[p] ?? p}</option>)}
            </select>
          ) : (
            <select className={sel} value={String(value.preset)} onChange={(e) => set({ preset: Number(e.target.value) })}>
              {SVT_PRESETS.map(([n, l]) => <option key={n} value={n}>{n} · {l}</option>)}
            </select>
          )}
        </label>
        <label className="space-y-1">
          <div className="text-xs text-zinc-500">How close to the original (VMAF)</div>
          <select className={sel} value={value.vmaf} onChange={(e) => set({ vmaf: Number(e.target.value) })}>
            {VMAF_LABELS.map(([n, l]) => <option key={n} value={n}>{l}</option>)}
          </select>
        </label>
        <label className="space-y-1">
          <div className="text-xs text-zinc-500">How thorough the test is</div>
          <select className={sel} value={value.accuracy} onChange={(e) => set({ accuracy: e.target.value })}>
            {Object.entries(ACC_LABELS).map(([k, [l]]) => <option key={k} value={k}>{l}</option>)}
          </select>
          <div className="text-[11px] text-zinc-500">{ACC_LABELS[value.accuracy]?.[1]}</div>
        </label>
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-2 text-xs text-zinc-500">
        Only worth it if the file gets at least
        <select className={small} value={value.min_saving_pct} onChange={(e) => set({ min_saving_pct: Number(e.target.value) })}>
          {[15, 20, 25, 30, 40, 50].map((n) => <option key={n} value={n}>{n} %</option>)}
        </select>
        smaller.
      </div>
      <p className="mt-3 text-xs text-zinc-400">
        ab-av1 will encode {ACC_LABELS[value.accuracy]?.[1].split(' –')[0]} on the {value.encoder === 'av1_qsv' ? 'GPU' : 'CPU'}, try one quality setting (CRF)
        after another, and pick the one that gives the smallest file while every sample still measures at least VMAF {value.vmaf}.
        Nothing in the library changes. A later “Shrink” uses exactly these settings.
      </p>
    </div>
  )
}

function TestRuns({ f, running, onUse, open, setOpen }: { f: FileRow; running: boolean; onUse: (id: number) => void; open: number | null; setOpen: (id: number | null) => void }) {
  if (!f.tests.length) return null
  return (
    <div className="mt-2 overflow-x-auto">
      <table className="w-full text-xs">
        <thead><tr className="text-left text-zinc-500">
          <th className="py-1 pr-3 font-normal">Tested</th><th className="pr-3 font-normal">Settings</th><th className="pr-3 font-normal">Result</th><th />
        </tr></thead>
        <tbody>
          {f.tests.map((t) => {
            const inUse = t.id === f.test_id && f.status !== 'done'
            return (
              <tr key={t.id} className={clsx('border-t border-zinc-800/60 align-top', inUse && 'bg-amber-500/5', !t.current && 'opacity-50')}>
                <td className="whitespace-nowrap py-1.5 pr-3 text-zinc-500">{timeAgo(t.at)}</td>
                <td className="py-1.5 pr-3 text-zinc-300">{describe(t.settings)}{t.drop_dynamic ? ' · as HDR10' : ''}</td>
                <td className="py-1.5 pr-3">
                  {t.ok ? <span className="text-zinc-200">
                    {formatBytes(f.size)} → about <b>{formatBytes(t.new_size)}</b> <span className="text-emerald-300">({pct(f.size, t.new_size)} smaller)</span>,
                    VMAF {t.vmaf?.toFixed(2)} at CRF {t.crf}. The whole film takes about {dur(t.encode_seconds)}.
                    <span className="text-zinc-500"> Test took {dur(t.test_seconds)}.</span></span>
                    : <span className="text-zinc-400">{t.note || 'No setting found'}</span>}
                  {!t.current && <span className="text-zinc-500"> (the file has changed since)</span>}
                </td>
                <td className="whitespace-nowrap py-1.5 text-right">
                  {inUse ? <span className="mr-2 rounded bg-amber-500/20 px-1.5 py-0.5 text-amber-300">Used by Shrink</span>
                    : t.ok && t.current && f.status !== 'done' && f.status !== 'encoding' &&
                      <button disabled={running} onClick={() => onUse(t.id)} className="mr-2 rounded border border-zinc-700 px-2 py-0.5 hover:border-amber-500/60">Use this</button>}
                  {t.clips.length > 0 && <button onClick={() => setOpen(open === t.id ? null : t.id)}
                    className={clsx('rounded border px-2 py-0.5', open === t.id ? 'border-amber-500/60 text-amber-300' : 'border-zinc-700')}>Compare</button>}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function GpuCard({ encoder, onChange }: { encoder: string; onChange: () => void }) {
  const qc = useQueryClient()
  const setEnc = useMutation({ mutationFn: (e: string) => api('/settings', { method: 'PUT', json: { shrink: { encoder: e } } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['shrink'] }); onChange() } })
  const q = useQuery({ queryKey: ['shrink-gpu'], queryFn: () => api<Gpu>('/shrink/gpu'), staleTime: 60_000 })
  const again = useMutation({ mutationFn: () => api<Gpu>('/shrink/gpu-check', { method: 'POST' }),
    onSuccess: (d) => { qc.setQueryData(['shrink-gpu'], d); onChange() } })
  const d = again.data ?? q.data
  return (
    <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-3 text-sm">
      <div className="flex items-center gap-2">
        <Cpu size={15} className={d?.ok ? 'text-emerald-300' : 'text-zinc-500'} />
        <span className="font-medium">Intel GPU</span>
        {(q.isLoading || again.isPending) ? <span className="text-xs text-zinc-500"><Loader2 size={12} className="mr-1 inline animate-spin" />checking…</span>
          : d && <span className={clsx('rounded px-1.5 py-0.5 text-xs', d.ok ? 'bg-emerald-500/15 text-emerald-300' : 'bg-red-500/15 text-red-300')}>
            {d.ok ? 'found and encodes AV1' : 'not usable'}</span>}
        <button onClick={() => again.mutate()} className="ml-auto text-xs text-zinc-500 hover:text-zinc-200">Check again</button>
      </div>
      {d?.steps && (
        <ul className="mt-2 space-y-1 text-xs">
          {d.steps.map((s) => (
            <li key={s.label} className="flex gap-2">
              {s.ok ? <Check size={13} className="mt-0.5 shrink-0 text-emerald-400" /> : <X size={13} className="mt-0.5 shrink-0 text-red-400" />}
              <span className="shrink-0 text-zinc-300">{s.label}</span><span className="min-w-0 break-words text-zinc-500">{s.detail}</span>
            </li>
          ))}
        </ul>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-zinc-500">
        Encode with
        <div className="flex overflow-hidden rounded-lg border border-zinc-700">
          {([['libsvtav1', 'CPU'], ['av1_qsv', 'Intel GPU']] as const).map(([k, l]) => (
            <button key={k} onClick={() => setEnc.mutate(k)} disabled={setEnc.isPending}
              className={clsx('px-2.5 py-1', encoder === k ? 'bg-amber-500/20 text-amber-300' : 'text-zinc-300 hover:bg-zinc-800')}>{l}</button>
          ))}
        </div>
        {encoder === 'av1_qsv' && d && !d.ok && <span className="text-red-300">the GPU isn't usable, so tests and encodes will fail</span>}
        {encoder === 'libsvtav1' && d?.ok && <span>the GPU is much faster; files are usually a little bigger at the same VMAF</span>}
      </div>
    </div>
  )
}

function JobBar({ job }: { job: Job }) {
  const stop = useMutation({ mutationFn: () => api(`/jobs/${job.id}/stop`, { method: 'POST' }) })
  const p = Math.round((job.progress ?? 0) * 100)
  return (
    <div className="rounded-xl border border-sky-500/30 bg-sky-500/5 p-3 text-sm">
      <div className="flex items-center gap-2">
        <Loader2 size={14} className="animate-spin text-sky-300" />
        <span className="font-medium">{job.title}</span>
        <span className="ml-auto tabular-nums text-sky-200">{p} %</span>
        <button onClick={() => stop.mutate()} title="Stop: the original is never touched by a stopped job" className="rounded border border-zinc-700 px-1.5 py-0.5 text-xs hover:border-red-500/60">
          <Square size={11} className="mr-1 inline" />Stop</button>
      </div>
      <div className="mt-2 h-2 overflow-hidden rounded-full bg-zinc-800"><div className="h-full bg-sky-400 transition-all" style={{ width: `${p}%` }} /></div>
      <p className="mt-1.5 text-xs text-zinc-300">{job.message || 'starting…'}</p>
    </div>
  )
}

function Compare({ f, clips, testId }: { f: FileRow; clips: Clip[]; testId?: number | null }) {
  const [part, setPart] = useState(clips[0]?.part ?? 0)
  const [pos, setPos] = useState(50)
  const [cant, setCant] = useState<string | null>(null)
  const [full, setFull] = useState(false)
  const [drag, setDrag] = useState(false)
  const box = useRef<HTMLDivElement>(null)
  const a = useRef<HTMLVideoElement>(null)
  const b = useRef<HTMLVideoElement>(null)
  const c = clips.find((x) => x.part === part) ?? clips[0]
  const suffix = c.part >= 0 ? String(c.part) : ''
  const q = testId ? `?test=${testId}` : ''
  const [orig, av1] = [`/api/shrink/${f.file_id}/clip/orig${suffix}${q}`, `/api/shrink/${f.file_id}/clip/av1${suffix}${q}`]
  const frame = 1 / 24

  const sync = () => {
    const me = a.current, other = b.current
    if (!me || !other) return
    if (Math.abs(other.currentTime - me.currentTime) > 0.04) other.currentTime = me.currentTime
    if (me.paused !== other.paused) (me.paused ? other.pause() : other.play().catch(() => {}))
  }
  const togglePlay = () => { const v = a.current; if (v) (v.paused ? v.play().catch(() => {}) : v.pause()) }
  const step = (n: number) => { const v = a.current; if (v) { v.pause(); v.currentTime = Math.max(0, v.currentTime + n * frame) } }
  const toggleFull = () => {
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {})
    else box.current?.requestFullscreen().catch(() => {})
  }
  useEffect(() => {
    const onFs = () => { const on = document.fullscreenElement === box.current; setFull(on); if (on) box.current?.focus() }
    document.addEventListener('fullscreenchange', onFs)
    return () => document.removeEventListener('fullscreenchange', onFs)
  }, [])
  useEffect(() => {          // in fullscreen the keys work wherever focus is
    if (!full) return
    const h = (e: KeyboardEvent) => { if (document.activeElement !== box.current) onKey(e) }
    document.addEventListener('keydown', h)
    return () => document.removeEventListener('keydown', h)
  })
  const onKey = (e: React.KeyboardEvent | KeyboardEvent) => {
    const k = e.key.toLowerCase()
    if (k === ' ') { e.preventDefault(); togglePlay() }
    else if (k === 'arrowleft') { e.preventDefault(); step(-1) }
    else if (k === 'arrowright') { e.preventDefault(); step(1) }
    else if (k === 'f') toggleFull()
    else if (k === '1') setPos(100)            // whole picture: original
    else if (k === '2') setPos(0)              // whole picture: AV1
    else if (k === '3') setPos(50)
    else if (k === 'a') setPos((p) => (p >= 50 ? 0 : 100))   // flip between them on the same frame
  }
  const moveLine = (clientX: number) => {
    const r = box.current?.getBoundingClientRect()
    if (r) setPos(Math.max(0, Math.min(100, ((clientX - r.left) / r.width) * 100)))
  }
  const showing = pos >= 99.5 ? 'Original' : pos <= 0.5 ? 'AV1' : null

  return (
    <div className="mt-3 w-full max-w-5xl">
      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs">
        {clips.map((x) => (
          <button key={x.part} onClick={() => setPart(x.part)}
            className={clsx('rounded-full px-2.5 py-1', x.part === c.part ? 'bg-amber-500/20 text-amber-300' : 'bg-zinc-800 text-zinc-400 hover:text-zinc-200')}>
            {x.at != null ? `At ${Math.floor(x.at / 60)}:${String(Math.floor(x.at % 60)).padStart(2, '0')}` : 'Clip'}</button>
        ))}
        <span className="text-zinc-500">this clip: {formatBytes(c.orig)} → {formatBytes(c.av1)} ({pct(c.orig, c.av1)} smaller)</span>
        <button onClick={toggleFull} className="ml-auto rounded border border-zinc-700 px-2 py-0.5 text-zinc-300 hover:border-amber-500/60">Fullscreen (F)</button>
      </div>
      <div ref={box} tabIndex={0} onKeyDown={onKey}
        onPointerDown={(e) => { if ((e.target as HTMLElement).tagName !== 'BUTTON') { setDrag(true); moveLine(e.clientX); (e.currentTarget as HTMLElement).focus() } }}
        onPointerMove={(e) => drag && moveLine(e.clientX)} onPointerUp={() => setDrag(false)} onPointerLeave={() => setDrag(false)}
        className={clsx('relative cursor-ew-resize select-none overflow-hidden bg-black outline-none focus:ring-1 focus:ring-amber-500/40',
          full ? 'flex h-screen w-screen items-center justify-center' : 'rounded-lg')}>
        <div className="relative w-full">
          <video key={orig} ref={a} src={orig} muted loop playsInline preload="auto" className={clsx('block w-full', full && 'max-h-screen object-contain')}
            onPlay={sync} onPause={sync} onSeeked={sync} onTimeUpdate={sync}
            onError={() => setCant('orig')} onLoadedData={(e) => { if (!e.currentTarget.videoWidth) setCant('orig') }} />
          <video key={av1} ref={b} src={av1} muted loop playsInline preload="auto" onError={() => setCant('av1')}
            className={clsx('pointer-events-none absolute inset-0 h-full w-full', full && 'object-contain')} style={{ clipPath: `inset(0 0 0 ${pos}%)` }} />
          <div className="pointer-events-none absolute inset-y-0 w-0.5 bg-amber-400/90" style={{ left: `${pos}%`, display: showing ? 'none' : undefined }} />
          <span className="pointer-events-none absolute left-2 top-2 rounded bg-black/70 px-1.5 text-xs">{showing ?? 'Original'}</span>
          {!showing && <span className="pointer-events-none absolute right-2 top-2 rounded bg-black/70 px-1.5 text-xs">AV1</span>}
        </div>
        <div className="absolute inset-x-0 bottom-0 flex flex-wrap items-center gap-2 bg-gradient-to-t from-black/80 to-transparent px-3 pb-2 pt-6 text-xs text-zinc-200">
          <button onClick={togglePlay} className="rounded bg-black/60 px-2 py-1">Play / pause (space)</button>
          <button onClick={() => step(-1)} className="rounded bg-black/60 px-2 py-1">◀ frame</button>
          <button onClick={() => step(1)} className="rounded bg-black/60 px-2 py-1">frame ▶</button>
          <button onClick={() => setPos((p) => (p >= 50 ? 0 : 100))} className="rounded bg-black/60 px-2 py-1">Flip A/B (A)</button>
          <button onClick={toggleFull} className="ml-auto rounded bg-black/60 px-2 py-1">{full ? 'Exit fullscreen (F)' : 'Fullscreen (F)'}</button>
        </div>
        {cant && <div className="absolute inset-x-0 top-12 mx-auto w-fit rounded bg-black/80 px-3 py-1.5 text-xs text-amber-200">
          This browser can’t play the {cant === 'orig' ? `original (${(f.codec ?? '').toUpperCase()})` : 'AV1 clip'} – try Chrome, Edge or Safari
          {cant === 'orig' && f.codec === 'hevc' ? ' with HEVC support' : ''}.</div>}
      </div>
      <p className="mt-1 text-[11px] text-zinc-500">
        The same frames: left of the line the original, right of it AV1. Drag in the picture to move the line.
        Keys: space play/pause · ←/→ one frame · A flip the whole picture between original and AV1 · 1 original · 2 AV1 · 3 split · F fullscreen.
        {f.hdr && ' HDR shows without tone mapping in the browser, so colours look flat on both sides.'}
      </p>
    </div>
  )
}

function Stat({ label, value, sub, tone }: { label: string; value: string; sub?: string; tone?: string }) {
  return (
    <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-3">
      <div className="text-xs text-zinc-500">{label}</div>
      <div className={clsx('mt-0.5 text-lg font-semibold', tone)}>{value}</div>
      {sub && <div className="text-[11px] text-zinc-500">{sub}</div>}
    </div>
  )
}

function Row({ f, running, act, test, use }: { f: FileRow; running: boolean; act: (id: number, a: string) => void
  test: (ids: number[], drop?: boolean) => void; use: (testId: number) => void }) {
  const [open, setOpen] = useState<number | null>(null)       // which test's clips are being compared (0: the active ones)
  const [s, tone] = f.status ? STATUS[f.status] ?? [f.status, 'bg-zinc-800'] : [f.why_not ? 'Not shrunk' : 'Not tested', 'bg-zinc-800 text-zinc-400']
  const saving = f.estimate ? f.size - f.estimate : null
  return (
    <div className="py-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="min-w-0 text-sm font-medium text-zinc-100">{label(f)}</span>
        <span className={clsx('rounded px-1.5 py-0.5 text-xs', tone)}>{s}</span>
        <span className="text-xs text-zinc-500">
          {(f.codec ?? '?').toUpperCase()} · {res(f.width, f.height)}{f.bits && f.bits > 8 ? ` ${f.bits}-bit` : ''}{f.hdr ? ` · ${f.hdr.toUpperCase()}` : ''} ·
          {' '}{formatBytes(f.size)} · {f.gb_per_hour ?? '–'} GB/h · {mbit(f.video_bitrate)}
        </span>
        <span className="ml-auto flex flex-wrap gap-1.5 text-xs">
          {f.status !== 'done' && !(f.hdr_choice && !f.drop_dynamic) && (
            <button disabled={running || !!f.why_not} onClick={() => test([f.file_id], f.drop_dynamic)}
              title={f.why_not ? `Can't be shrunk: ${f.why_not}` : running ? 'Another AV1 job is running' : 'Test with the settings above. Changes nothing.'}
              className="rounded border border-zinc-700 px-2 py-0.5 hover:border-amber-500/60 disabled:cursor-not-allowed disabled:opacity-40"><Play size={11} className="mr-1 inline" />Test with these settings</button>)}
          {['tested', 'approved', 'failed'].includes(f.status ?? '') && f.crf != null &&
            <button disabled={running} onClick={() => act(f.file_id, 'now')} title={f.settings ? `Uses: ${describe(f.settings)}, CRF ${f.crf}` : undefined}
              className="rounded border border-amber-500/50 bg-amber-500/10 px-2 py-0.5 text-amber-200 disabled:opacity-40">Shrink now</button>}
          {f.status === 'tested' && <button onClick={() => act(f.file_id, 'approve')} className="rounded border border-zinc-700 px-2 py-0.5">Shrink tonight</button>}
          {f.status === 'approved' && <button onClick={() => act(f.file_id, 'cancel')} className="rounded border border-zinc-700 px-2 py-0.5">Cancel</button>}
          {f.can_undo && <button onClick={() => act(f.file_id, 'undo')} className="rounded border border-zinc-700 px-2 py-0.5 hover:border-red-500/60"><RotateCcw size={11} className="mr-1 inline" />Undo</button>}
          {f.clips.length > 0 && !f.tests.length && <button onClick={() => setOpen(open === 0 ? null : 0)}
            className={clsx('rounded border px-2 py-0.5', open === 0 ? 'border-amber-500/60 text-amber-300' : 'border-zinc-700')}>Compare</button>}
        </span>
      </div>
      {f.why_not && <p className="mt-1 text-xs text-zinc-400">Can't be shrunk: {f.why_not}</p>}
      {f.hdr_choice && !f.drop_dynamic && f.status !== 'done' && (
        <div className="mt-2 flex flex-wrap items-center gap-3 rounded-lg border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-xs">
          <span className="text-zinc-300">{f.hdr_choice}</span>
          <button disabled={running} onClick={() => test([f.file_id], true)}
            className="ml-auto inline-flex items-center gap-1 rounded-lg bg-amber-500 px-2.5 py-1 font-medium text-zinc-950 hover:bg-amber-400 disabled:opacity-50">
            <Play size={11} />Test as HDR10 ({f.dv_profile != null ? 'without Dolby Vision' : 'without HDR10+'})</button>
        </div>
      )}
      {f.drop_dynamic && f.status !== 'done' && <p className="mt-1 text-xs text-amber-200/80">Will become {f.hdr_result} – chosen for this file.</p>}
      {f.note && <p className={clsx('mt-1 text-xs', f.status === 'failed' ? 'text-red-300' : 'text-zinc-400')}>{f.note}</p>}

      {(f.status === 'tested' || f.status === 'approved' || f.status === 'encoding') && f.estimate && (
        <div className="mt-2 grid grid-cols-2 gap-x-6 gap-y-1 text-xs text-zinc-400 sm:grid-cols-4">
          <div>Size: <span className="text-zinc-200">{formatBytes(f.size)} → about {formatBytes(f.estimate)}</span></div>
          <div>Saves: <span className="text-emerald-300">{formatBytes(saving)} ({pct(f.size, f.estimate)})</span></div>
          <div>Quality: <span className="text-zinc-200">VMAF {f.quality?.mean} (min {f.quality?.bar})</span> at CRF {f.crf}</div>
          <div>Encode takes about {dur(f.predicted_seconds)} on {f.encoder === 'av1_qsv' ? 'the GPU' : 'the CPU'}</div>
        </div>
      )}
      {f.status === 'done' && f.before && f.after && (
        <div className="mt-2 grid grid-cols-2 gap-x-6 gap-y-1 text-xs text-zinc-400 sm:grid-cols-4">
          <div>Size: <span className="text-zinc-200">{formatBytes(f.before.size)} → {formatBytes(f.after.size)}</span></div>
          <div>Saved: <span className="text-emerald-300">{formatBytes(f.before.size - f.after.size)} ({pct(f.before.size, f.after.size)})</span></div>
          <div>Picture: {(f.before.codec ?? '?').toUpperCase()} {mbit(f.before.video_bitrate)} → AV1 {mbit(f.after.video_bitrate)}</div>
          <div>GB/hour: {f.before.gb_per_hour} → {f.after.gb_per_hour}</div>
          <div>Quality: VMAF {f.quality?.mean} (min {f.quality?.bar}) at CRF {f.crf}</div>
          <div>Encoded in {dur(f.encode_seconds)} on {f.encoder === 'av1_qsv' ? 'the GPU' : 'the CPU'}</div>
          <div>{f.done_at && `Shrunk ${timeAgo(f.done_at)}`}</div>
          <div>{f.can_undo ? 'Original kept for Undo' : 'Original no longer kept'}</div>
        </div>
      )}
      {f.attempts.length > 0 && (
        <details className="mt-1 text-xs text-zinc-500">
          <summary className="cursor-pointer hover:text-zinc-300">How ab-av1 searched ({f.attempts.length} tries{f.test_seconds ? `, ${dur(f.test_seconds)}` : ''})</summary>
          <table className="mt-1 text-zinc-400">
            <thead><tr className="text-zinc-500"><td className="pr-4">CRF</td><td className="pr-4">VMAF</td><td>Size</td></tr></thead>
            <tbody>{f.attempts.map((a, i) => (
              <tr key={i} className={a.crf === f.crf ? 'text-amber-200' : ''}>
                <td className="pr-4 tabular-nums">{a.crf}</td><td className={clsx('pr-4 tabular-nums', a.vmaf < (f.quality?.bar ?? 95) && 'text-red-300')}>{a.vmaf?.toFixed(2)}</td>
                <td className="tabular-nums">{a.percent?.toFixed(0)} %</td>
              </tr>))}</tbody>
          </table>
        </details>
      )}
      <TestRuns f={f} running={running} onUse={use} open={open} setOpen={setOpen} />
      {open === 0 && f.clips.length > 0 && <Compare f={f} clips={f.clips} testId={null} />}
      {open != null && open !== 0 && (() => { const t = f.tests.find((x) => x.id === open); return t && t.clips.length > 0
        ? <><p className="mt-2 text-xs text-zinc-400">Comparing: {describe(t.settings)} → CRF {t.crf}, VMAF {t.vmaf?.toFixed(2)}</p><Compare key={t.id} f={f} clips={t.clips} testId={t.id} /></> : null })()}
    </div>
  )
}

export default function ShrinkPage({ itemId }: { itemId: number }) {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['item', itemId, 'shrink'], queryFn: () => api<Data>(`/items/${itemId}/shrink`) })
  const jobs = useQuery({ queryKey: ['jobs'], queryFn: () => api<Job[]>('/jobs') })
  const [season, setSeason] = useState<number | null>(null)
  const [dropAll, setDropAll] = useState(false)
  const [tset, setTset] = useState<TestSet | null>(null)
  const refresh = () => { qc.invalidateQueries({ queryKey: ['item', itemId, 'shrink'] }); qc.invalidateQueries({ queryKey: ['inbox'] }); qc.invalidateQueries({ queryKey: ['jobs'] }) }
  const act = useMutation({ mutationFn: (v: { id: number; a: string }) => api(`/shrink/${v.id}/${v.a}`, { method: 'POST' }), onSuccess: refresh })
  const use = useMutation({ mutationFn: (id: number) => api(`/shrink/test/${id}/use`, { method: 'POST' }), onSuccess: refresh })
  const test = useMutation({ mutationFn: (body: { season?: number | null; file_ids?: number[]; drop_dynamic?: boolean; settings?: TestSet | null }) => api(`/items/${itemId}/shrink/test`, { method: 'POST', json: body }), onSuccess: refresh })
  const d = q.data
  const ids = useMemo(() => new Set([itemId, ...(d?.files.map((f) => f.item_id) ?? [])]), [d, itemId])
  const mine = (jobs.data ?? []).filter((j) => (j.status === 'running' || j.status === 'paused') && j.kind.startsWith('shrink') && j.item_id != null && ids.has(j.item_id))
  const runningIds = mine.map((j) => j.id).join()
  const prev = useRef(runningIds)
  useEffect(() => {      // a job just finished or a step ended: read the results again
    if (prev.current !== runningIds) qc.invalidateQueries({ queryKey: ['item', itemId, 'shrink'] })
    prev.current = runningIds
  }, [runningIds, qc, itemId])
  const pref = useMutation({ mutationFn: (v: { mode: string | null; season?: number }) => api(`/items/${itemId}/shrink`, { method: 'PUT', json: v }), onSuccess: refresh })

  if (q.isLoading) return <p className="text-sm text-zinc-500">Reading…</p>
  if (q.error) return <p className="text-sm text-red-300">{(q.error as Error).message}</p>
  const current: TestSet = tset ?? { encoder: d!.settings.encoder, preset: d!.settings.encoder === 'av1_qsv' ? null : d!.settings.preset,
    vmaf: d!.settings.vmaf, min_saving_pct: d!.settings.min_saving_pct, accuracy: 'normal' }
  const files = d!.files.filter((f) => season == null || f.season === season)
  const t = d!.totals
  const running = mine.length > 0
  const needsChoice = files.some((f) => f.hdr_choice && !f.drop_dynamic && f.status !== 'done')
  const sel = files.filter((f) => !f.why_not && f.status !== 'done' && (!f.hdr_choice || f.drop_dynamic || dropAll))

  return (
    <div className="space-y-5">
      <div className="grid gap-4 lg:grid-cols-[1fr_24rem]">
        <div className="space-y-3">
          <p className="text-sm text-zinc-400">
            Shrinking re-encodes only the picture to AV1 with <span className="text-zinc-200">ab-av1</span>. Audio, subtitles and fonts are copied untouched.
            “Test” changes nothing: choose settings below, test, compare the results side by side, pick one with “Use this”.
            The file is only replaced after “Shrink”, and the original is kept {d!.settings.keep_days} days for Undo.
          </p>
          {mine.map((j) => <JobBar key={j.id} job={j} />)}
          {test.error && <p className="text-sm text-red-300">{(test.error as Error).message}</p>}
          {act.error && <p className="text-sm text-red-300">{(act.error as Error).message}</p>}
        </div>
        <GpuCard encoder={d!.settings.encoder} onChange={refresh} />
      </div>

      <TestPanel value={current} onChange={setTset} qsv={d!.qsv_presets ?? []} />
      {use.error && <p className="text-sm text-red-300">{(use.error as Error).message}</p>}

      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        <Stat label={d!.kind === 'show' ? 'Episodes' : 'Files'} value={String(t.files)} sub={`${t.eligible} can be shrunk`} />
        <Stat label="Size now" value={formatBytes(t.size) || '–'} />
        <Stat label="Tested, can save" value={t.tested ? formatBytes(t.estimate_saving) : '–'} sub={t.tested ? `${t.tested} file${t.tested === 1 ? '' : 's'}` : 'nothing tested yet'} tone="text-amber-200" />
        <Stat label="Shrunk, saved" value={t.done ? formatBytes(t.saved) : '–'} sub={t.done ? `${t.done} file${t.done === 1 ? '' : 's'}` : undefined} tone="text-emerald-300" />
        <Stat label="Encoder" value={d!.settings.encoder === 'av1_qsv' ? 'Intel GPU' : 'CPU'} sub={d!.encoders[d!.settings.encoder]} />
      </div>

      {d!.kind !== 'episode' && (
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-xs text-zinc-400"
          title="At night (in Curate's night window) Curate tests candidates on its own and proposes them under Fixes. “Test” here works regardless.">
          <span className="flex items-center gap-2">At night
            <ModePicker mode={d!.mode} inherited={d!.general ? 'on' : 'off'} onPick={(m) => pref.mutate({ mode: m })} /></span>
          {d!.seasons.length > 1 && d!.seasons.map((s) => (
            <span key={s} className="flex items-center gap-2">{s === 0 ? 'Specials' : `Season ${s}`}
              <ModePicker mode={d!.season_modes[String(s)] ?? null} inherited={(d!.mode ?? (d!.general ? 'on' : 'off'))} onPick={(m) => pref.mutate({ mode: m, season: s })} /></span>
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        {d!.seasons.length > 1 && (
          <>
            <button onClick={() => setSeason(null)} className={clsx('rounded-full px-3 py-1 text-sm', season == null ? 'bg-amber-500/20 text-amber-300' : 'bg-zinc-800 text-zinc-400')}>All seasons</button>
            {d!.seasons.map((s) => (
              <button key={s} onClick={() => setSeason(s)} className={clsx('rounded-full px-3 py-1 text-sm', season === s ? 'bg-amber-500/20 text-amber-300' : 'bg-zinc-800 text-zinc-400')}>
                {s === 0 ? 'Specials' : `Season ${s}`}</button>
            ))}
          </>
        )}
        {needsChoice && d!.files.length > 1 && (
          <label className="ml-auto flex items-center gap-2 text-xs text-zinc-300" title="Dolby Vision 7/8.1 and HDR10+ files become HDR10: the dynamic metadata can't come along to AV1">
            <input type="checkbox" checked={dropAll} onChange={(e) => setDropAll(e.target.checked)} className="accent-amber-500" />
            Include Dolby Vision / HDR10+ files as HDR10</label>
        )}
        {sel.length > 0 && d!.files.length > 1 && (
          <button disabled={running || test.isPending} onClick={() => test.mutate({ ...(season == null ? {} : { season }), drop_dynamic: dropAll, settings: current })}
            className={clsx(!needsChoice && 'ml-auto', 'inline-flex items-center gap-1.5 rounded-lg bg-amber-500 px-3 py-1.5 text-sm font-medium text-zinc-950 hover:bg-amber-400 disabled:opacity-50')}>
            <Play size={14} />{d!.kind === 'show' ? (season == null ? `Test all ${sel.length} episodes` : `Test season ${season} (${sel.length})`) : `Test all ${sel.length}`}
          </button>
        )}
      </div>

      <div className="divide-y divide-zinc-800/70">
        {files.map((f) => <Row key={f.file_id} f={f} running={running} act={(id, a) => act.mutate({ id, a })} test={(file_ids, drop) => test.mutate({ file_ids, drop_dynamic: drop, settings: current })} use={(id) => use.mutate(id)} />)}
      </div>
    </div>
  )
}
