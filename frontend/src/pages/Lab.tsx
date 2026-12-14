import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import Hls from 'hls.js'
import clsx from 'clsx'
import { FlaskConical, Play, Shuffle, Square } from 'lucide-react'
import { api, type Item, type ListItem } from '../lib/api'

type Cue = { s: number; e: number; t: string }
type Decision = { general?: string; video?: { codec?: string; decision?: string; width?: number; height?: number; dovi?: boolean; bit_depth?: number } | null
  audio?: { codec?: string; decision?: string; channels?: number } | null; container?: string }
type Started = { session: string; url: string; decision: Decision; decision_ms: number; duration?: number; title: string
  file?: { codec?: string; dynamic_range?: string } }
type Mode = 'direct' | '1080p' | '720p'
type TStatus = { found: boolean; speed?: number; throttled?: boolean; video?: string; width?: number; height?: number
  source_codec?: string; hw_requested?: boolean; hw_decoding?: string; hw_encoding?: string }
type Source = { id: string; file: string; language?: string; forced?: boolean; sdh?: boolean }
type Seek = { from: number; to: number; ms: number; buffered: boolean }

const HEVC_MIME = 'video/mp4; codecs="hvc1.1.6.L120.90"'
const fmt = (t: number) => {
  if (!isFinite(t)) return '–'
  const s = Math.max(0, Math.floor(t))
  return `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
}
const ms = (n?: number | null) => (n == null ? '–' : n < 1000 ? `${Math.round(n)} ms` : `${(n / 1000).toFixed(1)} s`)

function testCues(duration: number): Cue[] {
  const out: Cue[] = []
  for (let t = 0; t < Math.max(duration, 60); t += 1) out.push({ s: t, e: t + 1, t: `Test ${fmt(t)}` })
  return out
}

/** Binary search for the cue showing at time t. */
function cueAt(cues: Cue[], t: number): string {
  let lo = 0, hi = cues.length - 1, found = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (cues[mid].s <= t) { found = mid; lo = mid + 1 } else hi = mid - 1
  }
  const lines: string[] = []
  for (let i = found; i >= 0 && i > found - 6; i--) if (cues[i].s <= t && t < cues[i].e) lines.unshift(cues[i].t)
  return lines.join('\n')
}

/**
 * Plex's first transcoded segment often carries video only; the audio starts in the next one.
 * hls.js then sets up the browser with a video buffer alone, and fails when audio arrives
 * ("Attempting to append to the audio SourceBuffer, but it does not exist").
 * When the playlist says there is audio, announce an AAC track up front so both buffers exist.
 */
function announceAudio(hls: Hls) {
  const trigger = hls.trigger.bind(hls) as (event: string, data: unknown) => boolean
  ;(hls as unknown as { trigger: typeof trigger }).trigger = (event, data) => {
    if (event === Hls.Events.BUFFER_CODECS) {
      const d = data as { audio?: unknown; video?: unknown; audiovideo?: unknown }
      const lvl = hls.levels?.[0]
      const wantsAudio = !!(lvl?.audioCodec || /mp4a/.test(lvl?.attrs?.CODECS ?? ''))
      if (d.video && !d.audio && !d.audiovideo && wantsAudio) {
        d.audio = { id: 'main', container: 'audio/mp4', codec: 'mp4a.40.2', levelCodec: 'mp4a.40.2', metadata: { channelCount: 2 } }
      }
    }
    return trigger(event, data)
  }
}

export default function Lab() {
  const [params, setParams] = useSearchParams()
  const itemId = Number(params.get('item')) || null
  return (
    <div className="px-8 py-6">
      <div className="flex items-center gap-3">
        <FlaskConical className="text-amber-400" size={22} />
        <h1 className="text-2xl font-semibold">Player lab</h1>
      </div>
      <p className="text-sm text-zinc-500">Plays from Plex the way Plex Web does, with Curatarr's own subtitle drawn on top. Measures start and seek times.</p>
      <Picker onPick={(id) => setParams({ item: String(id) })} />
      {itemId && <PlayerTest key={itemId} itemId={itemId} initialSource={params.get('sub')} initialAt={Number(params.get('t')) || 0} />}
    </div>
  )
}

function Picker({ onPick }: { onPick: (id: number) => void }) {
  const [q, setQ] = useState('')
  const [show, setShow] = useState<number | null>(null)
  const results = useQuery({
    queryKey: ['lab-search', q], enabled: q.length >= 2,
    queryFn: async () => {
      const [m, s] = await Promise.all([
        api<{ items: ListItem[] }>(`/items?kind=movie&q=${encodeURIComponent(q)}&limit=8`),
        api<{ items: ListItem[] }>(`/items?kind=show&q=${encodeURIComponent(q)}&limit=5`)])
      return [...(m.items ?? []), ...(s.items ?? [])].slice(0, 12)
    },
  })
  const series = useQuery({ queryKey: ['item', show], enabled: !!show, queryFn: () => api<Item>(`/items/${show}`) })
  return (
    <div className="mt-4 max-w-2xl">
      <input value={q} onChange={(e) => { setQ(e.target.value); setShow(null) }} placeholder="Search a movie or series"
        className="w-full rounded-lg border border-zinc-800 bg-zinc-900 px-3 py-2 text-sm outline-none focus:border-amber-500/60" />
      {q.length >= 2 && !show && (
        <div className="mt-2 flex flex-wrap gap-2">
          {(results.data ?? []).map((it) => (
            <button key={it.id} onClick={() => (it.kind === 'show' ? setShow(it.id) : (onPick(it.id), setQ('')))}
              className="rounded-md border border-zinc-800 bg-zinc-900 px-2.5 py-1 text-sm text-zinc-300 hover:border-zinc-600">
              {it.title}{it.year ? ` (${it.year})` : ''}{it.kind === 'show' ? ' ›' : ''}
            </button>
          ))}
        </div>
      )}
      {show && (
        <div className="mt-2 flex max-h-48 flex-wrap gap-1.5 overflow-auto">
          {(series.data?.episodes ?? []).map((ep) => (
            <button key={ep.id} onClick={() => { onPick(ep.id); setQ(''); setShow(null) }}
              className="rounded-md border border-zinc-800 bg-zinc-900 px-2 py-0.5 text-xs text-zinc-300 hover:border-zinc-600">
              S{String(ep.season).padStart(2, '0')}E{String(ep.episode).padStart(2, '0')} {ep.title}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

function PlayerTest({ itemId, initialSource, initialAt }: { itemId: number; initialSource?: string | null; initialAt?: number }) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const hlsRef = useRef<Hls | null>(null)
  const sessionRef = useRef<string | null>(null)
  const [mode, setMode] = useState<Mode>('720p')
  const [note, setNote] = useState<string | null>(null)
  const [diag, setDiag] = useState<string[]>([])
  const [tstatus, setTstatus] = useState<TStatus | null>(null)
  const [ahead, setAhead] = useState(0)
  const [stalls, setStalls] = useState(0)
  const [playing, setPlaying] = useState<Mode | null>(null)
  const playingRef = useRef(playing); playingRef.current = playing
  const fellBack = useRef(false)
  const hevcSupported = useMemo(() => typeof MediaSource !== 'undefined' && MediaSource.isTypeSupported(HEVC_MIME), [])
  const [hevc, setHevc] = useState(false)
  const [started, setStarted] = useState<Started | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [timing, setTiming] = useState<{ click?: number; decision?: number; manifest?: number; frame?: number }>({})
  const [seeks, setSeeks] = useState<Seek[]>([])
  const [now, setNow] = useState(0)
  const [streamDuration, setStreamDuration] = useState<number | null>(null)

  const [source, setSource] = useState(initialSource || 'test')
  const [offset, setOffset] = useState(0)
  const sources = useQuery({ queryKey: ['subsources', itemId], queryFn: () => api<Source[]>(`/items/${itemId}/subtitles/sources`) })
  const cuesQ = useQuery({
    queryKey: ['subcues', itemId, source], enabled: source !== 'test',
    queryFn: () => api<Cue[]>(`/items/${itemId}/subtitles/cues?source=${encodeURIComponent(source)}`),
  })
  const cues = source === 'test' ? testCues(streamDuration ?? started?.duration ?? 7200) : cuesQ.data ?? []
  const overlayRef = useRef<HTMLDivElement>(null)
  const cuesRef = useRef<Cue[]>(cues); cuesRef.current = cues
  const offsetRef = useRef(offset); offsetRef.current = offset

  // Seek measurement: from 'seeking' until the first new frame is on screen.
  const pendingSeek = useRef<{ t0: number; from: number; to: number; buffered: boolean } | null>(null)
  const lastTime = useRef(0)
  const startT0 = useRef<number | null>(null)

  const draw = useCallback((t: number) => {
    if (overlayRef.current) overlayRef.current.textContent = cueAt(cuesRef.current, t - offsetRef.current)
  }, [])

  // Stopping tells Curatarr, which reports the playback stopped to Plex (so it leaves Now Playing)
  // and stops Plex's transcoder. sendBeacon still gets through while the page is closing.
  const stop = useCallback(() => {
    const at = videoRef.current?.currentTime
    hlsRef.current?.destroy(); hlsRef.current = null
    if (sessionRef.current) navigator.sendBeacon(`/api/player/${sessionRef.current}/stop${at != null && isFinite(at) ? `?at=${at.toFixed(1)}` : ''}`)
    sessionRef.current = null
  }, [])
  // Paused a long time, or Curatarr ended the stream: where to pick up again on play.
  const [suspended, setSuspended] = useState<{ at: number; mode: Mode } | null>(null)
  const suspendedRef = useRef(suspended); suspendedRef.current = suspended
  useEffect(() => { window.addEventListener('pagehide', stop); return () => { window.removeEventListener('pagehide', stop); stop() } }, [stop])

  // Report the position to Plex like Plex Web does: Plex transcodes a stretch ahead of it and
  // rests, so without this it thinks playback is still at the start and the player runs dry.
  useEffect(() => {
    if (!started) return
    const v = videoRef.current
    let pausedAt: number | null = null
    const suspend = (why: string) => {
      if (!v || !sessionRef.current) return
      const at = v.currentTime
      stop()
      setSuspended({ at, mode: playingRef.current ?? '720p' })
      setNote(why)
    }
    const report = () => {
      const sid = sessionRef.current
      if (!sid || !v) return
      const state = v.paused ? 'paused' : v.readyState < 3 ? 'buffering' : 'playing'
      pausedAt = v.paused ? (pausedAt ?? Date.now()) : null
      // Don't keep Plex busy for a paused player: after 5 minutes the stream is stopped.
      if (pausedAt && Date.now() - pausedAt > 5 * 60_000) return suspend('Paused for 5 minutes, so the stream from Plex was stopped. Press play to continue from here.')
      api(`/player/${sid}/timeline`, { method: 'POST', json: { time: v.currentTime, state, duration: isFinite(v.duration) ? v.duration : undefined } })
        .catch((e) => { if (String(e?.message ?? e).match(/expired|Unknown/i)) suspend('The stream from Plex had ended. Press play to continue from here.') })
    }
    const t = setInterval(report, 5000)
    const events = ['seeked', 'pause', 'play', 'waiting']
    events.forEach((e) => v?.addEventListener(e, report))
    report()
    return () => { clearInterval(t); events.forEach((e) => v?.removeEventListener(e, report)) }
  }, [started])

  // Play pressed on the video after the stream was stopped: start it again where it was.
  useEffect(() => {
    const v = videoRef.current
    if (!v) return
    const onPlay = () => { const s = suspendedRef.current; if (s) start(s.mode, s.at) }
    v.addEventListener('play', onPlay)
    return () => v.removeEventListener('play', onPlay)
  })

  // Plex's transcoder speed and the buffer ahead, to tell a slow server from a slow network.
  useEffect(() => {
    if (!started) return
    const t = setInterval(() => {
      const v = videoRef.current
      if (v) {
        let a = 0
        for (let i = 0; i < v.buffered.length; i++) if (v.currentTime >= v.buffered.start(i) - 0.2 && v.currentTime <= v.buffered.end(i)) a = v.buffered.end(i) - v.currentTime
        setAhead(a)
      }
      if (sessionRef.current) api<TStatus>(`/player/${sessionRef.current}/status`).then(setTstatus).catch(() => {})
    }, 2000)
    return () => clearInterval(t)
  }, [started])

  // Draw the subtitle on every presented frame, so it is right even straight after a seek.
  useEffect(() => {
    const v = videoRef.current
    if (!v) return
    let handle = 0
    const hasRvfc = 'requestVideoFrameCallback' in v
    const onFrame = (_: number, meta: VideoFrameCallbackMetadata) => {
      draw(meta.mediaTime)
      if (startT0.current != null) {
        const f = performance.now() - startT0.current
        startT0.current = null
        setTiming((x) => ({ ...x, frame: f }))
      }
      const p = pendingSeek.current
      if (p && !v.seeking) {
        pendingSeek.current = null
        const took = performance.now() - p.t0
        setSeeks((s) => [{ from: p.from, to: p.to, ms: took, buffered: p.buffered }, ...s].slice(0, 12))
      }
      handle = v.requestVideoFrameCallback(onFrame)
    }
    let raf = 0
    const loop = () => { draw(v.currentTime); raf = requestAnimationFrame(loop) }
    if (hasRvfc) handle = v.requestVideoFrameCallback(onFrame); else raf = requestAnimationFrame(loop)
    const onSeeking = () => {
      const to = v.currentTime
      const buffered = Array.from({ length: v.buffered.length }, (_, i) => [v.buffered.start(i), v.buffered.end(i)])
        .some(([a, b]) => to >= a && to < b - 0.5)
      pendingSeek.current = { t0: performance.now(), from: lastTime.current, to, buffered }
    }
    const onTime = () => { lastTime.current = v.currentTime; setNow(v.currentTime) }
    const onMeta = () => setStreamDuration(isFinite(v.duration) ? v.duration : null)
    const onWaiting = () => { if (!v.seeking && v.currentTime > 0.5) setStalls((n) => n + 1) }
    v.addEventListener('waiting', onWaiting)
    v.addEventListener('seeking', onSeeking)
    v.addEventListener('timeupdate', onTime)
    v.addEventListener('seeked', () => draw(v.currentTime))
    v.addEventListener('durationchange', onMeta)
    return () => {
      if (hasRvfc) v.cancelVideoFrameCallback(handle); else cancelAnimationFrame(raf)
      v.removeEventListener('seeking', onSeeking); v.removeEventListener('timeupdate', onTime)
      v.removeEventListener('durationchange', onMeta); v.removeEventListener('waiting', onWaiting)
    }
  }, [draw, started])

  useEffect(() => { if (videoRef.current) draw(videoRef.current.currentTime) }, [offset, source, cuesQ.data, draw])

  /** What in Plex's plan this browser cannot play, if anything. */
  const blocker = (d: Decision, allowHevc: boolean): string | null => {
    const v = d.video
    if (v && v.decision === 'copy') {
      const c = (v.codec ?? '').toLowerCase()
      if (c === 'hevc' || c === 'h265') {
        if (!allowHevc) return 'HEVC'
        if (v.dovi) return 'Dolby Vision'
      } else if (c && c !== 'h264') return c.toUpperCase()
    }
    const a = d.audio
    if (a && a.decision === 'copy' && a.codec && !['aac', 'mp3'].includes(a.codec.toLowerCase())) return a.codec.toUpperCase()
    return null
  }

  const start = async (useMode: Mode = mode, at = 0, reason: string | null = null) => {
    stop(); setError(null); setStarted(null); setStreamDuration(null); setSuspended(null)
    if (!reason) { setSeeks([]); fellBack.current = false; setDiag([]) }
    setTstatus(null); setStalls(0)
    setNote(reason)
    const click = performance.now()
    startT0.current = click
    setTiming({})
    try {
      const allowHevc = hevc && hevcSupported
      const s = await api<Started>('/player/start', { method: 'POST', json: { item_id: itemId, mode: useMode, hevc: allowHevc } })
      sessionRef.current = s.session
      setStarted(s); setPlaying(useMode)
      setTiming((x) => ({ ...x, decision: performance.now() - click }))
      const why = useMode === 'direct' ? blocker(s.decision, allowHevc) : null
      if (why && !fellBack.current) {
        fellBack.current = true
        return start('720p', at, `Plex wanted to send ${why} unchanged, which this browser can't play. Transcoding instead.`)
      }
      const v = videoRef.current!
      if (Hls.isSupported()) {
        const hls = new Hls({ maxBufferLength: 30, maxMaxBufferLength: 60, backBufferLength: 120, startPosition: at })
        hlsRef.current = hls
        announceAudio(hls)
        hls.on(Hls.Events.MANIFEST_PARSED, () => { setTiming((x) => ({ ...x, manifest: performance.now() - click })); v.play().catch(() => {}) })
        hls.on(Hls.Events.ERROR, (_, d) => {
          if (!d.fatal) return
          const lvl = hls.levels?.[hls.currentLevel >= 0 ? hls.currentLevel : 0]
          const me = v.error
          setDiag((x) => [...x, [
            `${useMode} · ${d.type}/${d.details}`,
            d.error?.message && `error: ${d.error.message}`,
            me && `media: ${me.code} ${me.message}`,
            lvl && `stream: ${lvl.attrs?.CODECS ?? `${lvl.videoCodec ?? '?'},${lvl.audioCodec ?? '?'}`} ${lvl.width ?? '?'}x${lvl.height ?? '?'}`,
            d.frag && `segment ${d.frag.sn} at ${d.frag.start.toFixed(1)} s`,
            `plex: video ${s.decision.video?.codec ?? '?'} ${s.decision.video?.decision ?? '?'}${s.decision.video?.bit_depth ? ` ${s.decision.video.bit_depth}-bit` : ''}, audio ${s.decision.audio?.codec ?? '?'} ${s.decision.audio?.decision ?? '?'} ${s.decision.audio?.channels ?? '?'} ch`,
          ].filter(Boolean).join('\n')])
          const codecError = /buffer(Append|IncompatibleCodecs|AddCodec)|IncompatibleCodecs/i.test(d.details)
          if (codecError && useMode === 'direct' && !fellBack.current) {
            fellBack.current = true
            start('720p', v.currentTime || at, `The browser rejected the direct stream (${d.details}). Transcoding instead.`)
            return
          }
          setError(`Playback error: ${d.details}${s.decision.video ? ` · video ${s.decision.video.codec} ${s.decision.video.decision}` : ''}${s.decision.audio ? ` · audio ${s.decision.audio.codec} ${s.decision.audio.decision}` : ''}`)
        })
        hls.loadSource(s.url)
        hls.attachMedia(v)
      } else if (v.canPlayType('application/vnd.apple.mpegurl')) {
        v.src = s.url
        v.addEventListener('loadedmetadata', () => { if (at) v.currentTime = at }, { once: true })
        v.play().catch(() => {})
      } else setError('This browser cannot play HLS')
    } catch (e) {
      startT0.current = null
      setError((e as Error).message)
    }
  }

  const jump = (d: number) => { const v = videoRef.current; if (v) v.currentTime = Math.max(0, Math.min((v.duration || 1e9) - 2, v.currentTime + d)) }
  const randomJump = () => { const v = videoRef.current; if (v && isFinite(v.duration)) v.currentTime = Math.random() * (v.duration - 10) }

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.tagName === 'INPUT') return
      if (e.key === 'ArrowLeft') jump(e.shiftKey ? -60 : -10)
      if (e.key === 'ArrowRight') jump(e.shiftKey ? 60 : 10)
      if (e.key === ' ') { e.preventDefault(); const v = videoRef.current; if (v) (v.paused ? v.play() : v.pause()) }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const unbuffered = seeks.filter((s) => !s.buffered)
  const avg = (xs: number[]) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null)
  const durationMismatch = started?.duration && streamDuration && Math.abs(started.duration - streamDuration) > 3

  return (
    <div className="mt-6 grid gap-6 xl:grid-cols-[minmax(0,1fr)_320px]">
      <div>
        <div className="relative overflow-hidden rounded-xl bg-black">
          <video ref={videoRef} controls playsInline className="aspect-video w-full" />
          <div ref={overlayRef} className="pointer-events-none absolute inset-x-0 bottom-[12%] whitespace-pre-line px-8 text-center text-xl font-medium text-white"
            style={{ textShadow: '0 0 4px #000, 0 0 2px #000' }} />
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
          <button onClick={() => start(mode, started ? 0 : initialAt ?? 0)} className="flex items-center gap-1.5 rounded-md bg-amber-500 px-3 py-1 font-medium text-zinc-950 hover:bg-amber-400">
            <Play size={14} />{started ? 'Restart' : 'Play'}
          </button>
          {started && (
            <button onClick={() => { stop(); setStarted(null); setSuspended(null); setPlaying(null); videoRef.current?.removeAttribute('src') }} className="flex items-center gap-1.5 rounded-md border border-zinc-700 px-3 py-1 text-zinc-300 hover:border-zinc-500">
              <Square size={14} />Stop
            </button>
          )}
          <span className="mx-1 h-5 w-px bg-zinc-800" />
          {[-60, -10, 10, 60, 600].map((d) => (
            <button key={d} onClick={() => jump(d)} className="rounded-md border border-zinc-800 bg-zinc-900 px-2.5 py-1 text-zinc-300 hover:border-zinc-600">
              {d > 0 ? '+' : '−'}{Math.abs(d) >= 60 ? `${Math.abs(d) / 60} min` : `${Math.abs(d)} s`}
            </button>
          ))}
          <button onClick={randomJump} className="flex items-center gap-1.5 rounded-md border border-zinc-800 bg-zinc-900 px-2.5 py-1 text-zinc-300 hover:border-zinc-600">
            <Shuffle size={14} />Random
          </button>
          <span className="ml-auto font-mono text-zinc-400">{fmt(now)} / {fmt(streamDuration ?? NaN)}</span>
        </div>
        {note && <p className="mt-2 text-xs text-amber-400">{note}</p>}
        {suspended && (
          <button onClick={() => start(suspended.mode, suspended.at)} className="mt-2 rounded-md border border-amber-500/50 px-3 py-1 text-xs text-amber-200 hover:border-amber-400">
            Continue from {fmt(suspended.at)}
          </button>
        )}
        {error && <p className="mt-2 text-sm text-red-400">{error}</p>}
        {diag.length > 0 && (
          <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap rounded-md bg-zinc-950 p-2 font-mono text-[11px] text-zinc-400 select-all">{diag.join('\n\n')}</pre>
        )}
        <div className="mt-4 flex flex-wrap items-center gap-3 text-sm">
          <select value={source} onChange={(e) => setSource(e.target.value)} className="rounded-md border border-zinc-800 bg-zinc-900 px-2 py-1.5 text-zinc-200">
            <option value="test">Test timecodes</option>
            {(sources.data ?? []).map((s) => <option key={s.id} value={s.id}>{s.file}</option>)}
          </select>
          <span className="text-zinc-500">Offset</span>
          <input type="range" min={-10} max={10} step={0.1} value={offset} onChange={(e) => setOffset(Number(e.target.value))} className="w-56 accent-amber-500" />
          <span className="w-16 font-mono text-zinc-300">{offset >= 0 ? '+' : ''}{offset.toFixed(1)} s</span>
          {offset !== 0 && <button onClick={() => setOffset(0)} className="text-xs text-zinc-500 hover:text-zinc-300">Reset</button>}
          {source !== 'test' && <span className="text-zinc-500">{cuesQ.isLoading ? 'Loading…' : `${cues.length} lines`}</span>}
        </div>
      </div>

      <aside className="space-y-4 text-sm">
        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <div className="flex gap-1 rounded-lg border border-zinc-800 bg-zinc-950 p-1">
            {(['720p', '1080p', 'direct'] as const).map((m) => (
              <button key={m} onClick={() => setMode(m)} className={clsx('flex-1 rounded-md px-2 py-1 text-xs font-medium',
                mode === m ? 'bg-zinc-700 text-zinc-100' : 'text-zinc-400 hover:text-zinc-200')}>
                {m === 'direct' ? 'Direct stream' : m === '720p' ? '720p (light)' : '1080p'}
              </button>
            ))}
          </div>
          <label className={clsx('mt-3 flex items-center gap-2 text-xs', hevcSupported ? 'text-zinc-400' : 'text-zinc-600')}>
            <input type="checkbox" checked={hevc} disabled={!hevcSupported} onChange={(e) => setHevc(e.target.checked)} className="accent-amber-500" />
            Allow HEVC {hevcSupported ? '(this browser can decode it)' : '(not supported in this browser)'}
          </label>
        </div>

        {started && (
          <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
            <div className="font-medium text-zinc-200">{started.title}</div>
            <Row k="Mode" v={playing === 'direct' ? 'Direct stream' : `Transcode ${playing}`} />
            <Row k="File" v={[started.file?.codec, started.file?.dynamic_range].filter(Boolean).join(' · ') || '–'} />
            <Row k="Plex" v={started.decision.general ?? '–'} />
            <Row k="Video" v={started.decision.video ? `${started.decision.video.codec ?? ''} ${started.decision.video.decision ?? ''}${started.decision.video.height ? ` · ${started.decision.video.height}p` : ''}${started.decision.video.dovi ? ' · DV' : ''}` : '–'} />
            <Row k="Audio" v={started.decision.audio ? `${started.decision.audio.codec ?? ''} ${started.decision.audio.decision ?? ''}${started.decision.audio.channels ? ` · ${started.decision.audio.channels} ch` : ''}` : '–'} />
            {durationMismatch && <p className="mt-2 text-xs text-amber-400">Stream length {fmt(streamDuration!)} differs from the file ({fmt(started.duration!)}). Subtitle times may need a correction.</p>}
          </div>
        )}

        <div className="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4">
          <div className="mb-1 font-medium text-zinc-200">Timing</div>
          <Row k="Plex decision" v={ms(started?.decision_ms)} />
          <Row k="Ready to play" v={ms(timing.manifest)} />
          <Row k="First frame" v={ms(timing.frame)} strong />
          <Row k="Seek, new position" v={ms(avg(unbuffered.map((s) => s.ms)))} strong />
          <Row k="Seek, already loaded" v={ms(avg(seeks.filter((s) => s.buffered).map((s) => s.ms)))} />
          <Row k="Buffered ahead" v={started ? `${ahead.toFixed(0)} s` : '–'} />
          <Row k="Stalls while playing" v={started ? String(stalls) : '–'} strong={stalls > 0} />
          {tstatus?.found && (
            <>
              <Row k="Plex transcoder" v={`${tstatus.speed != null ? `${Number(tstatus.speed).toFixed(1)}x` : '–'}${tstatus.throttled ? ' · ahead, resting' : ''}`} strong />
              <Row k="Hardware" v={tstatus.hw_requested
                ? `decode ${tstatus.hw_decoding || 'no'} · encode ${tstatus.hw_encoding || 'no'}`
                : 'not used'} />
              {tstatus.speed != null && tstatus.speed < 1.1 && !tstatus.throttled && (
                <p className="mt-2 text-xs text-amber-400">Plex transcodes slower than real time, so playback will buffer. Try 720p{tstatus.hw_requested ? '' : ', or turn on hardware transcoding in Plex'}.</p>
              )}
            </>
          )}
          {started && tstatus && !tstatus.found && <Row k="Plex transcoder" v="no session found" />}
          {seeks.length > 0 && (
            <div className="mt-3 space-y-0.5 font-mono text-xs text-zinc-500">
              {seeks.map((s, i) => (
                <div key={i} className="flex justify-between">
                  <span>{fmt(s.from)} → {fmt(s.to)}</span>
                  <span className={clsx(s.ms > 3000 ? 'text-red-400' : s.ms > 1500 ? 'text-amber-400' : 'text-emerald-400')}>{ms(s.ms)}{s.buffered ? ' ·' : ''}</span>
                </div>
              ))}
            </div>
          )}
          <p className="mt-3 text-xs text-zinc-600">← → 10 s, Shift 1 min, Space pause.</p>
        </div>
      </aside>
    </div>
  )
}

function Row({ k, v, strong }: { k: string; v: string; strong?: boolean }) {
  return (
    <div className="mt-1.5 flex justify-between gap-3">
      <span className="text-zinc-500">{k}</span>
      <span className={clsx('text-right', strong ? 'font-medium text-zinc-100' : 'text-zinc-300')}>{v}</span>
    </div>
  )
}
