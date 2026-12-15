import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useMutation } from '@tanstack/react-query'
import { AlertTriangle, Check, RefreshCcw } from 'lucide-react'
import clsx from 'clsx'
import { api, formatBytes } from '../lib/api'
import { Badge } from './Badges'

/** One file, split into General / Video / HDR / Audio / Subtitles, with standard names. */

const TRANSFER: Record<string, string> = { bt709: 'BT.709', smpte2084: 'PQ (SMPTE 2084)', 'arib-std-b67': 'HLG', smpte170m: 'BT.601', bt470bg: 'BT.601', 'bt2020-10': 'BT.2020' }
const PRIMARIES: Record<string, string> = { bt709: 'BT.709', bt2020: 'BT.2020', smpte170m: 'BT.601 NTSC', bt470bg: 'BT.601 PAL' }
const MATRIX: Record<string, string> = { bt709: 'BT.709', bt2020nc: 'BT.2020 NCL', bt2020c: 'BT.2020 CL', smpte170m: 'BT.601', bt470bg: 'BT.601' }
const named = (map: Record<string, string>, v?: string | null) => v ? (map[v] ?? v) : null

function Card({ title, children, right }: { title: string; children: ReactNode; right?: ReactNode }) {
  return (
    <section className="rounded-xl border border-zinc-800 bg-zinc-900/50">
      <div className="flex items-center justify-between border-b border-zinc-800 px-4 py-2.5">
        <h3 className="text-sm font-semibold text-zinc-200">{title}</h3>{right}
      </div>
      <div className="px-4 py-3">{children}</div>
    </section>
  )
}

function KV({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[9rem_1fr] gap-x-4 gap-y-1.5 text-sm">
      {items.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-zinc-500">{k}</dt>
          <dd className="min-w-0 break-words text-zinc-200">{v ?? <span className="text-red-300/80">Missing</span>}</dd>
        </div>
      ))}
    </dl>
  )
}

function Tracks({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  if (!rows.length) return <p className="text-sm text-zinc-500">None</p>
  return (
    <table className="w-full text-sm">
      <thead className="text-left text-xs uppercase tracking-wide text-zinc-500">
        <tr>{head.map((h) => <th key={h} className="pb-1.5 pr-3 font-medium">{h}</th>)}</tr>
      </thead>
      <tbody className="divide-y divide-zinc-800/70">
        {rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j} className="py-1.5 pr-3 align-top text-zinc-300">{c}</td>)}</tr>)}
      </tbody>
    </table>
  )
}

const tick = (b?: boolean) => b ? <Check size={14} className="text-emerald-400" /> : null
const lang = (name?: string, code?: string | null) => code ? name : <span className="text-red-300">Unknown</span>

export default function MediaInfo({ file, languages, itemId }: { file: any; languages: string[]; itemId: number }) {
  const v = file.video ?? {}
  const verify = useMutation({ mutationFn: () => api(`/items/${itemId}/scan`, { method: 'POST' }) })
  const fixColor = useMutation({ mutationFn: () => api('/fixes/color/apply', { method: 'POST', json: { file_ids: [file.id] } }) })
  const issues: { area: string; text: string; fix?: string | null }[] = file.issues ?? []
  const dv = v.dv_profile != null ? `Profile ${v.dv_profile}${v.dv_compat != null ? `.${v.dv_compat}` : ''}` : null

  return (
    <div className="mb-10 space-y-4">
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <span className="break-all font-mono text-zinc-300">{file.plex_path}</span>
        {file.source === 'ffprobe'
          ? <span className="text-xs text-emerald-400/80">Verified against the file{file.verified_at ? ` · ${file.verified_at}` : ''}</span>
          : <span className="text-xs text-amber-300/80" title="Plex's copy can be outdated, e.g. after Muxarr changed the file">From Plex · not verified against the file</span>}
        <button onClick={() => verify.mutate()} title="Read the file itself with ffprobe"
          className="ml-auto inline-flex items-center gap-1 text-xs text-zinc-400 hover:text-zinc-100">
          <RefreshCcw size={12} className={clsx(verify.isPending && 'animate-spin')} />{file.source === 'ffprobe' ? 'Read file again' : 'Verify against file'}
        </button>
      </div>

      {issues.length > 0 ? (
        <div className="rounded-xl border border-amber-500/30 bg-amber-500/5 px-4 py-3">
          <div className="mb-1.5 flex items-center gap-2 text-sm font-semibold text-amber-300"><AlertTriangle size={15} />{issues.length} thing{issues.length > 1 ? 's' : ''} to clean up</div>
          <ul className="space-y-1 text-sm">
            {issues.map((i, n) => (
              <li key={n} className="flex items-start gap-2 text-zinc-300">
                <span className="w-20 shrink-0 text-xs uppercase tracking-wide text-zinc-500">{i.area}</span>
                <span className="flex-1">{i.text}</span>
                {i.fix === 'Fixes' && file.color_fix?.status === 'fixable' && (
                  <button onClick={() => fixColor.mutate()} disabled={fixColor.isPending} className="text-xs font-medium text-amber-400 hover:text-amber-300">
                    {fixColor.isSuccess ? 'Fixing…' : `Set ${file.color_fix.target.label}`}</button>
                )}
                {i.fix === 'Fixes' && file.color_fix && file.color_fix.status !== 'fixable' && <span className="text-xs text-zinc-500">{file.color_fix.reason}</span>}
                {i.fix && i.fix !== 'Fixes' && <span className="text-xs text-zinc-500">fix with {i.fix}</span>}
              </li>
            ))}
          </ul>
        </div>
      ) : file.probe_status === 'ok' && (
        <div className="flex items-center gap-2 text-sm text-emerald-400"><Check size={15} />Metadata looks clean</div>
      )}

      <div className="grid gap-4 xl:grid-cols-2">
        <Card title="General">
          <KV items={[
            ['Container', file.container === 'matroska' ? 'MKV' : file.container?.toUpperCase()],
            ['Size', formatBytes(file.size)],
            ['Duration', file.duration ? `${Math.floor(file.duration / 3600)} h ${Math.round((file.duration % 3600) / 60)} min` : null],
            ['Hard links', file.nlink ? (file.nlink > 1 ? <span className="text-sky-300">{file.nlink} (shared with torrent client)</span> : '1') : <span className="text-zinc-500">not checked</span>],
          ]} />
        </Card>
        <Card title="Video">
          <KV items={[
            ['Codec', <span>{v.codec_name}{v.profile ? <span className="text-zinc-500"> · {v.profile}</span> : null}</span>],
            ['Encoder', v.encoder ?? <span className="text-zinc-500">not recorded</span>],
            ['Resolution', v.width ? `${v.resolution} · ${v.width}×${v.height}` : null],
            ['Bit depth', v.bits ? `${v.bits}-bit` : null],
            ['Frame rate', v.fps ? String(v.fps).replace(/^(\d+)\/1$/, '$1') : null],
            ['Bitrate', v.bitrate ? `${(v.bitrate / 1e6).toFixed(1)} Mb/s` : <span className="text-zinc-500">–</span>],
          ]} />
        </Card>
        <Card title="HDR & colour" right={v.dynamic_range && <Badge tone={v.dynamic_range === 'SDR' ? 'neutral' : 'warn'}>{v.dynamic_range}</Badge>}>
          <KV items={[
            ['Dynamic range', v.dynamic_range],
            ...(v.hdr_formats?.length ? [['HDR formats', v.hdr_formats.join(' · ')] as [string, ReactNode]] : []),
            ...(dv || v.deep?.dovi?.profile != null ? [['Dolby Vision', [
              dv ?? `Profile ${v.deep.dovi.profile}`,
              v.deep?.dovi?.el ? `${v.deep.dovi.el} enhancement layer` : null,
              v.deep?.dovi?.cm_version ? `CM ${v.deep.dovi.cm_version}` : null,
              (v.dv_profile ?? v.deep?.dovi?.profile) === 5 ? 'plays only on Dolby Vision devices' : null,
              (v.dv_profile ?? v.deep?.dovi?.profile) === 7 ? (v.deep?.dovi?.el === 'FEL' ? 'full enhancement layer: most players use only the HDR10 base' : 'Blu-ray dual layer') : null,
              v.deep?.dv_rpu && v.dv_profile == null ? 'RPU in the stream but not signalled in the container' : null,
            ].filter(Boolean).join(' · ')] as [string, ReactNode]] : []),
            ...(v.deep?.hdr10plus_tool?.present ? [['HDR10+', `present${v.deep.hdr10plus_tool.profile ? `, profile ${v.deep.hdr10plus_tool.profile}` : ''} (hdr10plus_tool)`] as [string, ReactNode]] : []),
            ...(v.deep?.mastering ? [['Mastering display', `${Math.round(v.deep.mastering.max_luminance ?? 0)} nits peak, ${v.deep.mastering.min_luminance ?? '?'} min`] as [string, ReactNode]] : []),
            ...(v.deep?.light ? [['Light level', `MaxCLL ${v.deep.light.max_cll} · MaxFALL ${v.deep.light.max_fall}`] as [string, ReactNode]] : []),
            ...(v.deep && !v.deep.read ? [['HDR details', <span className="text-amber-300">couldn't be read ({v.deep.error})</span>] as [string, ReactNode]] : []),
            ...(!v.deep && (v.bits ?? 8) > 8 ? [['HDR details', <span className="text-zinc-500">not read yet (Automations → Read HDR details)</span>] as [string, ReactNode]] : []),
            ['Transfer', named(TRANSFER, v.color_transfer)],
            ['Primaries', named(PRIMARIES, v.color_primaries)],
            ['Matrix', named(MATRIX, v.color_space)],
            ['Range', v.color_range === 'tv' ? 'Limited (TV)' : v.color_range === 'pc' ? 'Full (PC)' : v.color_range ?? <span className="text-zinc-500">–</span>],
          ]} />
        </Card>
        <Card title={`Audio (${file.audio?.length ?? 0})`}>
          <Tracks head={['Language', 'Format', 'Ch', 'Title', 'Default']} rows={(file.audio ?? []).map((a: any) => [
            lang(a.language_name, a.language), <span className="font-medium">{a.format}</span>, a.channels_label,
            <span className="text-zinc-400">{a.title}</span>, tick(a.default),
          ])} />
        </Card>
      </div>
      <Card title={`Subtitles (${(file.subtitles?.length ?? 0) + (file.sidecars?.length ?? 0)})`}
        right={<span className="flex items-center gap-1 text-xs text-zinc-500">Wanted: {languages.map((l) => (
          <Badge key={l} tone={file.sub_langs?.includes(l) ? 'good' : 'bad'}>{l}</Badge>))}</span>}>
        <Tracks head={['Language', 'Format', 'Where', 'Forced', 'SDH', 'Default', 'Title / file']} rows={[
          ...(file.subtitles ?? []).map((s: any) => [lang(s.language_name, s.language), s.format_name, 'Embedded', tick(s.forced), tick(s.sdh), tick(s.default), <span className="text-zinc-400">{s.title}</span>]),
          ...(file.sidecars ?? []).map((s: any) => [lang(s.language_name, s.language), s.format_name, <Badge tone="info">External</Badge>, tick(s.forced), tick(s.sdh), null, <span className="font-mono text-xs text-zinc-400">{s.file}</span>]),
        ]} />
      </Card>
      {fixColor.isError && <p className="text-sm text-red-300">{(fixColor.error as Error).message} <Link to="/fixes" className="underline">Fixes</Link></p>}
    </div>
  )
}
