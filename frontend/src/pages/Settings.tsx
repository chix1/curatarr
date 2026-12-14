import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { copyText } from '../lib/clipboard'
import { Check, Copy, Plus, RefreshCcw, ScanLine, Trash2, X } from 'lucide-react'
import clsx from 'clsx'
import { api, timeAgo, type Connection, type Settings } from '../lib/api'

const KINDS: { kind: string; label: string; port: number; key: string; color: string }[] = [
  { kind: 'plex', label: 'Plex', port: 32400, key: 'Plex token', color: 'bg-amber-500' },
  { kind: 'radarr', label: 'Radarr', port: 7878, key: 'API key', color: 'bg-yellow-400' },
  { kind: 'sonarr', label: 'Sonarr', port: 8989, key: 'API key', color: 'bg-sky-400' },
  { kind: 'bazarr', label: 'Bazarr', port: 6767, key: 'API key', color: 'bg-violet-400' },
  { kind: 'posterizarr', label: 'Posterizarr', port: 8000, key: 'API key (if set)', color: 'bg-pink-400' },
  { kind: 'muxarr', label: 'Muxarr', port: 8183, key: 'API key', color: 'bg-teal-400' },
  { kind: 'lingarr', label: 'Lingarr', port: 9876, key: 'API key', color: 'bg-indigo-400' },
]

const input = 'w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm outline-none focus:border-amber-500/70'
const btn = 'inline-flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium transition disabled:opacity-50'

export default function SettingsPage() {
  return (
    <div className="max-w-5xl space-y-10 px-8 py-6">
      <h1 className="text-2xl font-semibold">Settings</h1>
      <Connections />
      <LibrarySettings />
      <Actions />
      <SubtitleTools />
      <Webhooks />
    </div>
  )
}

function Section({ title, children, hint }: { title: string; hint?: string; children: React.ReactNode }) {
  return (
    <section>
      <h2 className="text-lg font-semibold">{title}</h2>
      {hint && <p className="mt-0.5 text-sm text-zinc-500">{hint}</p>}
      <div className="mt-4">{children}</div>
    </section>
  )
}

function Connections() {
  const { data } = useQuery({ queryKey: ['connections'], queryFn: () => api<Connection[]>('/connections') })
  const [adding, setAdding] = useState<string | null>(null)
  return (
    <Section title="Connections">
      <div className="grid gap-4 md:grid-cols-2">
        {KINDS.map((k) => {
          const conns = (data ?? []).filter((c) => c.kind === k.kind)
          return (
            <div key={k.kind} className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 font-medium"><span className={clsx('h-2.5 w-2.5 rounded-full', k.color)} />{k.label}</div>
                {adding !== k.kind && (conns.length === 0 || k.kind !== 'plex') && (
                  <button onClick={() => setAdding(k.kind)} className="inline-flex items-center gap-1 text-sm text-amber-400 hover:text-amber-300">
                    <Plus size={15} />Add
                  </button>
                )}
              </div>
              <div className="mt-3 space-y-3">
                {conns.map((c) => <ConnectionRow key={c.id} conn={c} meta={k} />)}
                {k.kind === 'plex' && conns.some((c) => c.status === 'ok') && <PlexLibraries />}
                {adding === k.kind && <ConnectionForm meta={k} onDone={() => setAdding(null)} />}
                {!conns.length && adding !== k.kind && <p className="text-sm text-zinc-500">Not connected</p>}
              </div>
            </div>
          )
        })}
      </div>
    </Section>
  )
}

function ConnectionRow({ conn, meta }: { conn: Connection; meta: (typeof KINDS)[number] }) {
  const [editing, setEditing] = useState(false)
  const test = useMutation({ mutationFn: () => api(`/connections/${conn.id}/test`, { method: 'POST' }) })
  const remove = useMutation({ mutationFn: () => api(`/connections/${conn.id}`, { method: 'DELETE' }) })
  if (editing) return <ConnectionForm meta={meta} conn={conn} onDone={() => setEditing(false)} />
  return (
    <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 p-3">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2 text-sm font-medium">
            <span className={clsx('h-2 w-2 rounded-full', conn.status === 'ok' ? 'bg-emerald-500' : conn.status === 'error' ? 'bg-red-500' : 'bg-zinc-500')} />
            {conn.name}
          </div>
          <div className="truncate font-mono text-xs text-zinc-500">{conn.url}</div>
          <div className={clsx('mt-1 text-xs', conn.status === 'error' ? 'text-red-300' : 'text-zinc-400')}>
            {conn.status_message} {conn.checked_at && <span className="text-zinc-600">· {timeAgo(conn.checked_at)}</span>}
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <button onClick={() => test.mutate()} disabled={test.isPending} title="Test" className="rounded p-1.5 text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100">
            <RefreshCcw size={15} className={clsx(test.isPending && 'animate-spin')} />
          </button>
          <button onClick={() => setEditing(true)} className="rounded px-2 py-1 text-xs text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100">Edit</button>
          <button onClick={() => confirm(`Remove ${conn.name}?`) && remove.mutate()} title="Remove" className="rounded p-1.5 text-zinc-500 hover:bg-zinc-800 hover:text-red-400">
            <Trash2 size={15} />
          </button>
        </div>
      </div>
    </div>
  )
}

function ConnectionForm({ meta, conn, onDone }: { meta: (typeof KINDS)[number]; conn?: Connection; onDone: () => void }) {
  const [name, setName] = useState(conn?.name ?? meta.label)
  const [url, setUrl] = useState(conn?.url ?? "")
  const [key, setKey] = useState('')
  const [result, setResult] = useState<{ status: string; message: string } | null>(null)
  const body = { kind: meta.kind, name, url, api_key: key, id: conn?.id }
  const test = useMutation({ mutationFn: () => api('/connections/test', { method: 'POST', json: body }), onSuccess: setResult,
    onError: (e: Error) => setResult({ status: 'error', message: e.message }) })
  const save = useMutation({
    mutationFn: () => conn ? api(`/connections/${conn.id}`, { method: 'PUT', json: body }) : api('/connections', { method: 'POST', json: body }),
    onSuccess: onDone, onError: (e: Error) => setResult({ status: 'error', message: e.message }),
  })
  return (
    <div className="space-y-2 rounded-lg border border-amber-500/30 bg-zinc-950/60 p-3">
      <input className={input} value={name} onChange={(e) => setName(e.target.value)} placeholder="Name" />
      <input className={clsx(input, 'font-mono')} value={url} onChange={(e) => setUrl(e.target.value)} placeholder={`http://host:${meta.port}`} />
      <input className={clsx(input, 'font-mono')} value={key} onChange={(e) => setKey(e.target.value)} type="password"
        placeholder={conn?.has_key ? `${meta.key} (saved ${conn.key_hint}, leave empty to keep)` : meta.key} />
      {result && <p className={clsx('text-xs', result.status === 'ok' ? 'text-emerald-400' : 'text-red-300')}>{result.status === 'ok' ? '✓ ' : ''}{result.message}</p>}
      <div className="flex gap-2 pt-1">
        <button onClick={() => test.mutate()} disabled={test.isPending} className={clsx(btn, 'border border-zinc-700 text-zinc-200 hover:border-zinc-500')}>
          {test.isPending ? 'Testing…' : 'Test'}
        </button>
        <button onClick={() => save.mutate()} disabled={save.isPending} className={clsx(btn, 'bg-amber-500 text-zinc-950 hover:bg-amber-400')}>
          <Check size={15} />Save
        </button>
        <button onClick={onDone} className={clsx(btn, 'ml-auto text-zinc-400 hover:text-zinc-100')}><X size={15} /></button>
      </div>
    </div>
  )
}

function LibrarySettings() {
  const { data } = useQuery({ queryKey: ['settings'], queryFn: () => api<Settings>('/settings') })
  const [form, setForm] = useState<Settings | null>(null)
  const [langs, setLangs] = useState('')
  useEffect(() => { if (data) { setForm(data); setLangs(data.subtitle_languages.join(', ')) } }, [data])
  const save = useMutation({ mutationFn: (s: Partial<Settings>) => api('/settings', { method: 'PUT', json: s }) })
  const detect = useMutation({
    mutationFn: () => api<{ mappings: { from: string; to: string }[]; checked: number; resolved: number }>('/settings/detect-mappings'),
    onSuccess: (r) => { if (r.mappings.length && form) setForm({ ...form, path_mappings: r.mappings }) },
  })
  if (!form) return null
  const set = (patch: Partial<Settings>) => setForm({ ...form, ...patch })
  const dirty = JSON.stringify({ ...form, subtitle_languages: langs.split(',').map((l) => l.trim()).filter(Boolean) }) !== JSON.stringify(data)

  return (
    <Section title="Library" hint="Plex paths are translated to paths inside this container, where your media is mounted.">
      <div className="space-y-6 rounded-xl border border-zinc-800 bg-zinc-900/50 p-4">
        <div>
          <label className="text-sm font-medium text-zinc-300">Path mappings</label>
          <div className="mt-2 space-y-2">
            {form.path_mappings.map((m, i) => (
              <div key={i} className="flex items-center gap-2">
                <input className={clsx(input, 'font-mono')} value={m.from} placeholder="Path in Plex, e.g. /data/media"
                  onChange={(e) => set({ path_mappings: form.path_mappings.map((x, j) => j === i ? { ...x, from: e.target.value } : x) })} />
                <span className="text-zinc-500">→</span>
                <input className={clsx(input, 'font-mono')} value={m.to} placeholder="Path here, e.g. /media"
                  onChange={(e) => set({ path_mappings: form.path_mappings.map((x, j) => j === i ? { ...x, to: e.target.value } : x) })} />
                <button onClick={() => set({ path_mappings: form.path_mappings.filter((_, j) => j !== i) })} className="p-2 text-zinc-500 hover:text-red-400"><Trash2 size={15} /></button>
              </div>
            ))}
            <div className="flex flex-wrap items-center gap-4">
              <button onClick={() => detect.mutate()} disabled={detect.isPending}
                className="inline-flex items-center gap-1 text-sm text-amber-400 hover:text-amber-300"><ScanLine size={15} />{detect.isPending ? 'Looking…' : 'Detect automatically'}</button>
              <button onClick={() => set({ path_mappings: [...form.path_mappings, { from: '', to: '/media' }] })}
                className="inline-flex items-center gap-1 text-sm text-zinc-400 hover:text-zinc-200"><Plus size={15} />Add manually</button>
              {detect.data && (detect.data.mappings.length
                ? <span className="text-sm text-emerald-400">Found {detect.data.resolved} of {detect.data.checked} sampled files – check and save</span>
                : <span className="text-sm text-red-300">No files found under /media. Check the Media path in the container settings.</span>)}
            </div>
          </div>
        </div>
        <div className="grid gap-4 sm:grid-cols-3">
          <label className="text-sm">
            <span className="font-medium text-zinc-300">Subtitle languages</span>
            <input className={clsx(input, 'mt-2')} value={langs} onChange={(e) => setLangs(e.target.value)} placeholder="sv, en" />
          </label>
          <label className="text-sm">
            <span className="font-medium text-zinc-300">Files per verify batch</span>
            <input type="number" min={10} max={5000} step={10} className={clsx(input, 'mt-2')} value={form.verify_batch_size}
              onChange={(e) => set({ verify_batch_size: Number(e.target.value) })} />
          </label>
          <label className="text-sm">
            <span className="font-medium text-zinc-300">Parallel file scans</span>
            <input type="number" min={1} max={16} className={clsx(input, 'mt-2')} value={form.scan_workers}
              onChange={(e) => set({ scan_workers: Number(e.target.value) })} />
          </label>
        </div>
        <div className="flex items-center gap-3">
          <button disabled={!dirty || save.isPending} onClick={() => save.mutate({ ...form, subtitle_languages: langs.split(',').map((l) => l.trim()).filter(Boolean) })}
            className={clsx(btn, 'bg-amber-500 text-zinc-950 hover:bg-amber-400')}><Check size={15} />Save</button>
          {save.isError && <span className="text-sm text-red-300">{(save.error as Error).message}</span>}
        </div>
      </div>
    </Section>
  )
}

function Actions() {
  const sync = useMutation({ mutationFn: () => api('/sync', { method: 'POST' }) })
  const plexInfo = useMutation({ mutationFn: () => api('/plexmedia/refresh', { method: 'POST' }) })
  const scan = useMutation({ mutationFn: () => api('/scan?mode=verify', { method: 'POST' }) })
  return (
    <Section title="Library actions" hint="New and changed files are read when Plex, Radarr or Sonarr report them, so disks are only woken when needed.">
      <div className="flex flex-wrap gap-3">
        <button onClick={() => sync.mutate()} className={clsx(btn, 'border border-zinc-700 bg-zinc-900 hover:border-zinc-500')}>
          <RefreshCcw size={15} />Sync library now
        </button>
        <button onClick={() => plexInfo.mutate()} className={clsx(btn, 'border border-zinc-700 bg-zinc-900 hover:border-zinc-500')}>
          <RefreshCcw size={15} />Refresh media info from Plex
        </button>
        <button onClick={() => confirm('Check every file and folder on disk? This wakes all disks and can take a while.') && scan.mutate()}
          className={clsx(btn, 'border border-zinc-700 bg-zinc-900 hover:border-zinc-500')}>
          <ScanLine size={15} />Verify all files
        </button>
        {(sync.error || scan.error) && <span className="self-center text-sm text-red-300">{((sync.error || scan.error) as Error).message}</span>}
      </div>
    </Section>
  )
}

function SubtitleTools() {
  const qc = useQueryClient()
  const tools = useQuery({ queryKey: ['tools'], queryFn: () => api<Record<string, { installed: boolean; what: string; note?: string }>>('/tools') })
  const install = useMutation({
    mutationFn: (name: string) => api(`/tools/${name}/install`, { method: 'POST' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['tools'] }),
  })
  return (
    <Section title="Subtitle tools" hint="Used by “Clean & sync” on a copy of a subtitle; nothing is written until you save it.">
      <div className="divide-y divide-zinc-800 rounded-xl border border-zinc-800 bg-zinc-900/50">
        {Object.entries(tools.data ?? {}).map(([name, t]) => (
          <div key={name} className="flex items-center gap-3 px-4 py-2.5 text-sm">
            <span className="w-24 font-medium text-zinc-200">{name}</span>
            <span className="flex-1 text-zinc-400">{t.what}{t.note && !t.installed ? <span className="block text-xs text-zinc-500">{t.note}</span> : null}</span>
            {t.installed ? <span className="text-xs text-emerald-400">Ready</span>
              : name === 'subcleaner' || name === 'alass' ? (
                <button onClick={() => install.mutate(name)} disabled={install.isPending}
                  className="rounded-md border border-zinc-700 px-2.5 py-1 text-xs text-zinc-200 hover:border-zinc-500">
                  {install.isPending && install.variables === name ? 'Downloading…' : 'Download'}
                </button>
              ) : <span className="text-xs text-red-300">Missing</span>}
          </div>
        ))}
      </div>
      {install.isError && <p className="mt-2 text-sm text-red-300">{(install.error as Error).message}</p>}
      <AutofixLimits />
    </Section>
  )
}

type Autofix = { max_offset_s: number; max_ads: number; min_kept_pct: number; max_other_pct: number; use_audio: boolean; batch: number }
type AutofixTest = { at: string; files: number; counts: { save: number; review: number; nothing: number; failed: number }
  reasons: [string, number][]; items: { item_id: number; file: string; verdict: string; reason: string }[] }
type AutofixState = { settings: Autofix; paused: { at: string; why: string } | null; test: AutofixTest | null
  saved: { id: number; item_id: number; created_at: string; message: string | null; ref: string; title: string; year?: number }[] }

/** How the "Clean & sync subtitles" automation decides on its own, with a test run that saves nothing. */
function AutofixLimits() {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['autofix'], queryFn: () => api<AutofixState>('/subtitles/autofix') })
  const trash = useQuery({ queryKey: ['settings'], queryFn: () => api<{ subtitle_trash_days?: number }>('/settings') })
  const done = () => { qc.invalidateQueries({ queryKey: ['autofix'] }); qc.invalidateQueries({ queryKey: ['subfix-review'] }) }
  const save = useMutation({ mutationFn: (v: Record<string, unknown>) => api('/settings', { method: 'PUT', json: v }), onSuccess: done })
  const test = useMutation({ mutationFn: (n: number) => api('/subtitles/autofix/test?limit=' + n, { method: 'POST' }) })
  const resume = useMutation({ mutationFn: () => api('/subtitles/autofix/resume', { method: 'POST' }), onSuccess: done })
  const undo = useMutation({ mutationFn: (id: number) => api(`/subfix/${id}/undo`, { method: 'POST' }), onSuccess: done })
  const undoAll = useMutation({ mutationFn: () => api('/subtitles/autofix/undo-all', { method: 'POST' }) })
  const [showSaved, setShowSaved] = useState(false)
  const [sure, setSure] = useState(false)
  const [showAll, setShowAll] = useState(false)
  const a = q.data?.settings
  if (!a) return null
  const field = (key: keyof Autofix, label: string, unit: string, hint: string, step = 1) => (
    <label className="flex items-center gap-2 text-sm text-zinc-400" title={hint}>
      {label}
      <input type="number" min={0} step={step} defaultValue={a[key] as number}
        onBlur={(e) => { const v = Number(e.target.value); if (!Number.isNaN(v) && v !== a[key]) save.mutate({ subtitle_autofix: { ...a, [key]: v } }) }}
        className="w-16 rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1 text-right text-zinc-100" />
      <span className="text-zinc-500">{unit}</span>
    </label>
  )
  const t = q.data?.test
  const items = t ? (showAll ? t.items : t.items.filter((x) => x.verdict === 'review' || x.verdict === 'error')) : []
  return (
    <div className="mt-4 rounded-xl border border-zinc-800 bg-zinc-900/50 px-4 py-3">
      <div className="text-sm font-medium text-zinc-200">Automatic Clean & sync</div>
      <p className="mt-0.5 max-w-3xl text-xs text-zinc-500">
        Timing is moved only when the evidence is clear: a trusted subtitle of the file (embedded, Bazarr 100 % or one you marked),
        two signals that agree, or very clear audio. The result is measured again before and after saving, and put back if it is off.
        Removing ads and hearing-impaired cues is fine in any amount within the guards below. When a run looks unusual it pauses itself.
      </p>
      {q.data?.paused && (
        <div className="mt-3 flex flex-wrap items-center gap-3 rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-200">
          <span>Paused: {q.data.paused.why}. Nothing is saved until you resume.</span>
          <button onClick={() => resume.mutate()} className="rounded bg-red-500/80 px-2.5 py-1 text-xs font-medium text-zinc-950 hover:bg-red-400">Resume</button>
        </div>
      )}
      <div className="mt-3 flex flex-wrap gap-x-6 gap-y-2">
        {field('max_ads', 'Ads removed at most', 'lines', 'subcleaner removing more than this many lines is unusual and goes to you')}
        {field('min_kept_pct', 'Lines left at least', '%', 'After removing cues and ads, at least this share of the lines must remain')}
        {field('max_other_pct', 'Other changes at most', '%', 'Changes that are not ads, hearing-impaired cues or small character fixes')}
        {field('max_offset_s', 'Timing moved at most', 's', 'A last sanity limit; the decision itself rests on how clear the timing evidence is', 1)}
        {field('batch', 'Subtitles per run', '', 'How many subtitles each nightly run handles')}
        <label className="flex items-center gap-2 text-sm text-zinc-400" title="Use the film's audio as a timing signal when no trusted subtitle gives a clear answer (about half a minute per film, once)">
          <input type="checkbox" checked={a.use_audio} onChange={(e) => save.mutate({ subtitle_autofix: { ...a, use_audio: e.target.checked } })} className="accent-amber-500" />
          Use the audio
        </label>
        <label className="flex items-center gap-2 text-sm text-zinc-400">
          Removed files kept in the trash
          <input type="number" min={1} defaultValue={trash.data?.subtitle_trash_days ?? 30}
            onBlur={(e) => { const v = Number(e.target.value); if (v > 0) save.mutate({ subtitle_trash_days: v }) }}
            className="w-16 rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1 text-right text-zinc-100" />
          <span className="text-zinc-500">days</span>
        </label>
      </div>
      <div className="mt-4 flex flex-wrap items-center gap-3 border-t border-zinc-800 pt-3">
        <button onClick={() => test.mutate(a.batch)} disabled={test.isPending}
          className="rounded-md border border-amber-500/50 px-3 py-1.5 text-sm text-amber-200 hover:bg-amber-500/10">Test on {a.batch} subtitles</button>
        <span className="text-xs text-zinc-500">Runs everything except saving, and shows what would happen.</span>
      </div>
      {(q.data?.saved.length ?? 0) > 0 && (
        <div className="mt-4 border-t border-zinc-800 pt-3 text-sm">
          <div className="flex flex-wrap items-center gap-3">
            <button onClick={() => setShowSaved(!showSaved)} className="text-zinc-300 hover:text-amber-300">
              Saved automatically: {q.data!.saved.length} file{q.data!.saved.length === 1 ? '' : 's'} {showSaved ? '▾' : '▸'}
            </button>
            {!sure ? <button onClick={() => setSure(true)} className="rounded-md border border-zinc-700 px-2.5 py-1 text-xs text-zinc-300 hover:border-red-400/60">Undo all…</button>
              : <span className="flex items-center gap-2 text-xs text-red-200">Put every original back?
                  <button onClick={() => { undoAll.mutate(); setSure(false) }} className="rounded bg-red-500/80 px-2 py-1 font-medium text-zinc-950">Yes, undo all</button>
                  <button onClick={() => setSure(false)} className="text-zinc-400">No</button></span>}
          </div>
          {showSaved && (
            <div className="mt-2 max-h-72 space-y-0.5 overflow-auto text-xs">
              {q.data!.saved.map((x) => (
                <div key={x.id} className="grid grid-cols-[9rem_minmax(0,16rem)_minmax(0,1fr)_auto] items-center gap-3">
                  <span className="text-zinc-500">{new Date(x.created_at).toLocaleString()}</span>
                  <a href={`/item/${x.item_id}`} target="_blank" className="truncate text-zinc-300 hover:text-amber-300" title={x.ref}>{x.title}{x.year ? ` (${x.year})` : ''}</a>
                  <span className="truncate text-zinc-500" title={x.message ?? ''}>{x.ref} · {x.message}</span>
                  <button onClick={() => undo.mutate(x.id)} className="text-zinc-400 hover:text-amber-300">Undo</button>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
      {t && (
        <div className="mt-3 text-sm">
          <div className="text-xs text-zinc-500">Last test {new Date(t.at).toLocaleString()} · {t.files} subtitles</div>
          <div className="mt-2 flex flex-wrap gap-2">
            {([['save', 'Would be saved', 'text-emerald-300'], ['nothing', 'Need nothing', 'text-zinc-300'], ['review', 'Would need you', 'text-amber-300'], ['failed', 'Failed', 'text-red-300']] as const).map(([k, l, c]) => (
              <div key={k} className="rounded-lg border border-zinc-800 bg-zinc-950/60 px-3 py-2">
                <div className="text-xs text-zinc-500">{l}</div><div className={'text-xl font-semibold ' + c}>{t.counts[k] ?? 0}</div>
              </div>
            ))}
          </div>
          {t.reasons.length > 0 && (
            <div className="mt-3 space-y-0.5 text-xs text-zinc-400">
              <div className="text-zinc-500">Why files would need you</div>
              {t.reasons.map(([r, n]) => <div key={r}><span className="mr-2 inline-block w-8 text-right text-zinc-200">{n}</span>{r}</div>)}
            </div>
          )}
          <div className="mt-3 max-h-72 space-y-0.5 overflow-auto text-xs">
            {items.map((x, i) => (
              <div key={i} className="grid grid-cols-[5rem_minmax(0,16rem)_minmax(0,1fr)] gap-3">
                <span className={x.verdict === 'save' ? 'text-emerald-300' : x.verdict === 'review' ? 'text-amber-300' : x.verdict === 'error' ? 'text-red-300' : 'text-zinc-500'}>{x.verdict}</span>
                <a href={`/item/${x.item_id}`} target="_blank" className="truncate text-zinc-300 hover:text-amber-300">{x.file}</a>
                <span className="truncate text-zinc-500" title={x.reason}>{x.reason}</span>
              </div>
            ))}
          </div>
          <button onClick={() => setShowAll(!showAll)} className="mt-1 text-xs text-zinc-500 hover:text-zinc-300">{showAll ? 'Only the ones that need you' : 'Show every file'}</button>
        </div>
      )}
    </div>
  )
}

function Webhooks() {
  const hooks = [['Radarr', 'radarr'], ['Sonarr', 'sonarr'], ['qbit_manage', 'qbit-manage'], ['Muxarr', 'muxarr']]
  return (
    <Section title="Webhooks" hint="Radarr/Sonarr: Settings → Connect → + → Webhook (POST). qbit_manage: add the URL under webhooks → function (e.g. rem_unregistered, tag_nohardlinks, cleanup_dirs) or run_end. Muxarr: Settings → Notifications → Webhook, with Completed and Failed ticked; for its full log, mount Muxarr's appdata folder into Curatarr read-only at /muxarr.">
      <div className="space-y-2">
        {hooks.map(([label, kind]) => <CopyRow key={kind} label={label} value={`${location.origin}/api/webhooks/${kind}`} />)}
      </div>
    </Section>
  )
}

function CopyRow({ label, value }: { label: string; value: string }) {
  const [state, setState] = useState<'idle' | 'copied' | 'select'>('idle')
  const field = useRef<HTMLInputElement>(null)
  const copy = async () => {
    if (await copyText(value)) {
      setState('copied')
    } else {
      field.current?.select()        // the browser refused: leave it selected for Ctrl+C
      setState('select')
    }
    setTimeout(() => setState('idle'), 2500)
  }
  return (
    <div className="flex items-center gap-3 rounded-lg border border-zinc-800 bg-zinc-900/50 px-3 py-2 text-sm">
      <span className="w-24 text-zinc-400">{label}</span>
      <input ref={field} readOnly value={value} onFocus={(e) => e.target.select()}
        className="flex-1 truncate bg-transparent font-mono text-zinc-200 outline-none" />
      {state === 'select' && <span className="text-xs text-amber-300">Press Ctrl+C</span>}
      <button onClick={copy} title="Copy" className="text-zinc-400 hover:text-zinc-100">
        {state === 'copied' ? <Check size={15} className="text-emerald-400" /> : <Copy size={15} />}
      </button>
    </div>
  )
}

type PlexSection = { key: string; title: string; type: string; included: boolean; items: number; locations: string[] }

function PlexLibraries() {
  const { data } = useQuery({ queryKey: ['plex-sections'], queryFn: () => api<PlexSection[]>('/plex/sections') })
  const save = useMutation({
    mutationFn: (excluded: string[]) => api('/settings', { method: 'PUT', json: { plex_excluded_sections: excluded } }),
  })
  const [pending, setPending] = useState<Record<string, boolean>>({})
  if (!data?.length) return null
  const included = (s: PlexSection) => pending[s.key] ?? s.included
  const dirty = data.some((s) => included(s) !== s.included)
  return (
    <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 p-3">
      <div className="text-sm font-medium text-zinc-300">Libraries to curate</div>
      <div className="mt-2 space-y-1.5">
        {data.map((s) => (
          <label key={s.key} className="flex cursor-pointer items-center gap-2.5 text-sm">
            <input type="checkbox" checked={included(s)} onChange={(e) => setPending({ ...pending, [s.key]: e.target.checked })}
              className="h-4 w-4 accent-amber-500" />
            <span className={clsx(!included(s) && 'text-zinc-500')}>{s.title}</span>
            <span className="text-xs text-zinc-500">{s.type === 'movie' ? 'movies' : 'series'}{s.included ? ` · ${s.items}` : ''}</span>
          </label>
        ))}
      </div>
      {dirty && (
        <button onClick={() => save.mutate(data.filter((s) => !included(s)).map((s) => s.key), { onSuccess: () => setPending({}) })}
          disabled={save.isPending} className={clsx(btn, 'mt-3 bg-amber-500 text-zinc-950 hover:bg-amber-400')}>
          <Check size={15} />Save and sync
        </button>
      )}
      <p className="mt-2 text-xs text-zinc-500">Left-out libraries are not curated, but their titles are not reported as missing in Unmatched.</p>
    </div>
  )
}
