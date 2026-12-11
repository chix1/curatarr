import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, Lock, Unlock, Wand2, X } from 'lucide-react'
import clsx from 'clsx'
import { api } from '../lib/api'

type Field = { name: string; label: string; kind: 'text' | 'number' | 'date' | 'longtext' | 'tags'; value: any; locked: boolean; suggestion: any }
type Meta = { fields: Field[]; missing: string[]; source?: string | null; guid?: string }

const asText = (f: Field, v: any) => f.kind === 'tags' ? (v ?? []).join(', ') : (v ?? '')
const fromText = (f: Field, t: string) => f.kind === 'tags' ? t.split(',').map((s) => s.trim()).filter(Boolean)
  : f.kind === 'number' ? (t ? Number(t) : null) : t

/** Every field visible at once. Click a value to edit; saving writes to Plex and locks the field. */
export default function MetadataEditor({ itemId }: { itemId: number }) {
  const qc = useQueryClient()
  const { data, error, isLoading } = useQuery({ queryKey: ['item', itemId, 'metadata'], queryFn: () => api<Meta>(`/items/${itemId}/metadata`) })
  const save = useMutation({
    mutationFn: (body: { changes?: Record<string, any>; locks?: Record<string, boolean> }) =>
      api<Meta>(`/items/${itemId}/metadata`, { method: 'PUT', json: body }),
    onSuccess: (m) => qc.setQueryData(['item', itemId, 'metadata'], m),
  })
  if (isLoading) return <p className="text-sm text-zinc-500">Reading from Plex…</p>
  if (error) return <p className="text-sm text-red-300">{(error as Error).message}</p>
  if (!data) return null
  const suggestions = data.fields.filter((f) => f.suggestion != null)

  return (
    <div>
      <div className="mb-2 flex flex-wrap items-center gap-3 text-xs text-zinc-500">
        <span>Saved straight to Plex. Edited fields are locked so Plex keeps them.</span>
        {suggestions.length > 0 && data.source && (
          <button onClick={() => save.mutate({ changes: Object.fromEntries(suggestions.filter((f) => !f.value || (Array.isArray(f.value) && !f.value.length)).map((f) => [f.name, f.suggestion])) })}
            disabled={!suggestions.some((f) => !f.value || (Array.isArray(f.value) && !f.value.length))}
            className="inline-flex items-center gap-1 text-amber-400 hover:text-amber-300 disabled:hidden">
            <Wand2 size={13} />Fill empty fields from {data.source}
          </button>
        )}
        {save.isError && <span className="text-red-300">{(save.error as Error).message}</span>}
      </div>
      <dl className="divide-y divide-zinc-800/70 rounded-xl border border-zinc-800 bg-zinc-900/50 px-4">
        {data.fields.map((f) => (
          <Row key={f.name} f={f} source={data.source} busy={save.isPending}
            onSave={(v) => save.mutate({ changes: { [f.name]: v } })}
            onLock={(l) => save.mutate({ locks: { [f.name]: l } })} />
        ))}
      </dl>
    </div>
  )
}

function Row({ f, source, busy, onSave, onLock }: { f: Field; source?: string | null; busy: boolean; onSave: (v: any) => void; onLock: (l: boolean) => void }) {
  const [editing, setEditing] = useState(false)
  const [text, setText] = useState(asText(f, f.value))
  useEffect(() => { if (!editing) setText(asText(f, f.value)) }, [f.value, editing])
  const empty = f.value == null || f.value === '' || (Array.isArray(f.value) && !f.value.length)
  const commit = () => { onSave(fromText(f, text)); setEditing(false) }

  return (
    <div className="grid grid-cols-[10rem_1fr_auto] items-start gap-4 py-2.5 text-sm">
      <dt className="pt-0.5 text-zinc-500">{f.label}</dt>
      <dd className="min-w-0">
        {editing ? (
          <div className="flex items-start gap-2">
            {f.kind === 'longtext'
              ? <textarea autoFocus rows={5} value={text} onChange={(e) => setText(e.target.value)} className="w-full rounded-lg border border-amber-500/50 bg-zinc-950 px-2 py-1.5 outline-none" />
              : <input autoFocus type={f.kind === 'number' ? 'number' : f.kind === 'date' ? 'date' : 'text'} value={text}
                  onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') commit(); if (e.key === 'Escape') setEditing(false) }}
                  placeholder={f.kind === 'tags' ? 'Comma separated' : ''}
                  className="w-full rounded-lg border border-amber-500/50 bg-zinc-950 px-2 py-1 outline-none" />}
            <button onClick={commit} disabled={busy} className="rounded p-1.5 text-emerald-400 hover:bg-zinc-800"><Check size={16} /></button>
            <button onClick={() => setEditing(false)} className="rounded p-1.5 text-zinc-400 hover:bg-zinc-800"><X size={16} /></button>
          </div>
        ) : (
          <button onClick={() => setEditing(true)} className={clsx('block w-full whitespace-pre-line break-words rounded px-1 -mx-1 text-left hover:bg-zinc-800/60',
            empty ? 'italic text-red-300/80' : 'text-zinc-200')}>
            {empty ? 'Missing' : f.kind === 'tags' ? f.value.join(', ') : String(f.value)}
          </button>
        )}
        {!editing && f.suggestion != null && (
          <div className="mt-1 flex items-start gap-2 text-xs text-zinc-500">
            <span className="shrink-0">{source}:</span>
            <span className="line-clamp-2 text-zinc-400">{f.kind === 'tags' ? f.suggestion.join(', ') : String(f.suggestion)}</span>
            <button onClick={() => onSave(f.suggestion)} disabled={busy} className="shrink-0 text-amber-400 hover:text-amber-300">Use</button>
          </div>
        )}
      </dd>
      <button onClick={() => onLock(!f.locked)} disabled={busy} title={f.locked ? 'Locked in Plex – click to unlock' : 'Not locked – Plex may change it on refresh'}
        className={clsx('rounded p-1 hover:bg-zinc-800', f.locked ? 'text-amber-400' : 'text-zinc-600')}>
        {f.locked ? <Lock size={15} /> : <Unlock size={15} />}
      </button>
    </div>
  )
}
