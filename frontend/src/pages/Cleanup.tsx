import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import clsx from 'clsx'
import { Check, Copy, Eraser, Pencil, Play, Plus, Shield, Trash2, X } from 'lucide-react'
import { api, formatBytes, imageUrl } from '../lib/api'

type Cond = { field: string; op: string; value?: string; join?: 'and' | 'or' }
type Section = { rules: Cond[]; join?: 'and' | 'or' }
type Rule = {
  id?: number; name: string; kind: 'movie' | 'show'; enabled: number | boolean; sections: Section[]
  action: string; list_exclusion: number | boolean; days: number; max_per_run: number; protect_final: number | boolean
  plex_collection: number | boolean; collection_title?: string | null; collection_home: number | boolean
  keep_ids?: number[]; unkeep_ids?: number[]
  queued?: number; queued_size?: number; next_due?: string | null; last_run?: string | null
  last_result?: { matched: number; added: number; left: number; handled: number; failed: number; freed: number } | null
}
type Field = { key: string; label: string; group: string; type: string; kinds: string[] }
type Overview = { favourites: { stars: number; tags: string[] }; rules: Rule[]; queued: number; queued_size: number; handled_30d: number; freed_30d: number; fields: Field[]
  ops: Record<string, { key: string; label: string }[]>; actions: Record<string, string>; has: { radarr: boolean; sonarr: boolean } }
type Match = { id: number; title: string; year?: number; kind: string; size?: number; in_arr: boolean; reasons: string[]; due?: string; matched_at?: string
  kept?: boolean; kept_everywhere?: boolean; final?: boolean; protected_why?: string | null; resolution?: string | null; imdb?: number | null; votes?: number | null; rating?: number | null }
type Preview = { count: number; size: number; protected: number; kept: number; not_in_arr: number; of: number; items: Match[] }
type History = { id: number; at: string; rule_name?: string; item_id: number; title: string; year?: number; action: string; list_exclusion: number; size?: number; ok: number; detail: string; by: string }

const NEW: Rule = { name: '', kind: 'movie', enabled: 1, sections: [{ rules: [{ field: 'year', op: 'lt', value: '1970' }] }], action: 'nothing',
  list_exclusion: 1, days: 30, max_per_run: 25, protect_final: 1, plex_collection: 0, collection_title: '', collection_home: 1 }

const TEMPLATES: { label: string; rule: Partial<Rule> }[] = [
  { label: 'Released before 1970', rule: { name: 'Released before 1970', sections: [{ rules: [{ field: 'year', op: 'lt', value: '1970' }] }] } },
  { label: 'Poorly rated (IMDb under 5, 1 000+ votes)', rule: { name: 'Poorly rated', sections: [{ rules: [{ field: 'imdb_rating', op: 'lt', value: '5' }, { field: 'imdb_votes', op: 'gt', value: '1000' }] }] } },
  { label: 'High rating, hardly any votes', rule: { name: 'High rating, few votes', sections: [{ rules: [{ field: 'imdb_rating', op: 'gt', value: '7.5' }, { field: 'imdb_votes', op: 'lt', value: '500' }] }] } },
  { label: 'Never watched, in Plex over 2 years', rule: { name: 'Never watched', sections: [{ rules: [{ field: 'watched', op: 'false' }, { field: 'plex_added', op: 'older', value: '730' }] }] } },
  { label: 'Series: ended and never watched', rule: { name: 'Ended, never watched', kind: 'show', sections: [{ rules: [{ field: 'series_status', op: 'eq', value: 'ended' }, { field: 'watched', op: 'false' }] }] } },
]

const daysLeft = (iso?: string | null) => iso ? Math.ceil((new Date(iso).getTime() - Date.now()) / 86_400_000) : null

export default function Cleanup() {
  const [params, setParams] = useSearchParams()
  const q = useQuery({ queryKey: ['cleanup'], queryFn: () => api<Overview>('/cleanup') })
  const editing = params.get('edit')
  const open = params.get('rule')
  const [draft, setDraft] = useState<Rule | null>(null)
  useEffect(() => {
    if (!editing) { setDraft(null); return }
    if (editing === 'new') setDraft((d) => d ?? { ...NEW })
    else {
      const r = q.data?.rules.find((x) => String(x.id) === editing)
      if (r) setDraft({ ...r })
    }
  }, [editing, q.data])
  const d = q.data
  if (!d) return <div className="px-8 py-6 text-zinc-500">Loading…</div>
  if (draft) return <Editor ov={d} draft={draft} setDraft={setDraft} close={() => setParams({})} />
  if (open) return <RuleView ov={d} id={Number(open)} close={() => setParams({})} edit={() => setParams({ edit: open })} />
  return (
    <div className="px-8 py-6">
      <div className="flex flex-wrap items-end gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Clean-up</h1>
          <p className="text-sm text-zinc-500">Rules that find titles you don't want, and have Radarr or Sonarr remove them after a waiting time.</p>
        </div>
        <NewMenu onPick={(r) => { setDraft({ ...NEW, ...r }); setParams({ edit: 'new' }) }} />
      </div>
      <div className="mt-5 grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Waiting to go" value={d.queued} hint={formatBytes(d.queued_size)} />
        <Stat label="Rules" value={d.rules.length} hint={`${d.rules.filter((r) => r.enabled).length} on`} />
        <Stat label="Handled, last 30 days" value={d.handled_30d} />
        <Stat label="Freed, last 30 days" value={formatBytes(d.freed_30d) || '0'} />
      </div>
      {!d.has.radarr && !d.has.sonarr && <p className="mt-4 text-sm text-amber-300">Add Radarr or Sonarr under Settings → Connections: nothing is removed without them.</p>}
      <div className="mt-6 grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {d.rules.map((r) => <RuleCard key={r.id} r={r} ov={d} />)}
        {d.rules.length === 0 && (
          <div className="rounded-xl border border-dashed border-zinc-700 p-6 text-sm text-zinc-400 md:col-span-2 xl:col-span-3">
            No rules yet. Start from a template with <span className="text-zinc-200">New rule</span>: you see what it matches before anything is saved,
            and a new rule only lists titles until you choose an action.
          </div>
        )}
      </div>
    </div>
  )
}

function Stat({ label, value, hint }: { label: string; value: number | string; hint?: string }) {
  return (
    <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-3">
      <div className="text-2xl font-semibold tabular-nums">{value}</div>
      <div className="mt-0.5 text-xs text-zinc-400">{label}{hint ? <span className="text-zinc-500"> · {hint}</span> : null}</div>
    </div>
  )
}

function NewMenu({ onPick }: { onPick: (r: Partial<Rule>) => void }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="relative ml-auto">
      <button onClick={() => setOpen(!open)} className="inline-flex items-center gap-1.5 rounded-lg bg-amber-500 px-3 py-2 text-sm font-medium text-zinc-950 hover:bg-amber-400">
        <Plus size={15} />New rule
      </button>
      {open && (
        <div className="absolute right-0 z-30 mt-2 w-80 rounded-xl border border-zinc-700 bg-zinc-950 p-1.5 shadow-2xl">
          <button onClick={() => onPick({})} className="block w-full rounded-lg px-3 py-2 text-left text-sm hover:bg-zinc-800">Empty rule</button>
          <div className="px-3 pb-1 pt-2 text-[11px] uppercase tracking-wide text-zinc-500">Templates</div>
          {TEMPLATES.map((t) => (
            <button key={t.label} onClick={() => onPick(t.rule)} className="block w-full rounded-lg px-3 py-2 text-left text-sm text-zinc-300 hover:bg-zinc-800">{t.label}</button>
          ))}
        </div>
      )}
    </div>
  )
}

function actionLabel(r: Rule, ov: Overview) {
  if (r.action === 'nothing') return 'Only lists them'
  return `${ov.actions[r.action]}${r.list_exclusion ? ', excluded from lists' : ''}, after ${r.days} day${r.days === 1 ? '' : 's'}`
}

function RuleCard({ r, ov }: { r: Rule; ov: Overview }) {
  const qc = useQueryClient()
  const [, setParams] = useSearchParams()
  const toggle = useMutation({ mutationFn: () => api('/cleanup/rules', { method: 'POST', json: { ...r, enabled: !r.enabled } }), onSuccess: () => qc.invalidateQueries({ queryKey: ['cleanup'] }) })
  const run = useMutation({ mutationFn: () => api(`/cleanup/rules/${r.id}/run`, { method: 'POST' }), onSuccess: () => setTimeout(() => qc.invalidateQueries({ queryKey: ['cleanup'] }), 2500) })
  const left = daysLeft(r.next_due)
  return (
    <div className={clsx('rounded-xl border border-zinc-800 bg-zinc-900/50 p-4', !r.enabled && 'opacity-60')}>
      <div className="flex items-start gap-3">
        <button onClick={() => toggle.mutate()} title={r.enabled ? 'On' : 'Off'}
          className={clsx('relative mt-1 h-5 w-9 shrink-0 rounded-full transition', r.enabled ? 'bg-amber-500' : 'bg-zinc-700')}>
          <span className={clsx('absolute top-0.5 h-4 w-4 rounded-full bg-white transition', r.enabled ? 'left-4.5' : 'left-0.5')} />
        </button>
        <div className="min-w-0 flex-1">
          <button onClick={() => setParams({ rule: String(r.id) })} className="text-left font-medium hover:text-amber-400">{r.name}</button>
          <div className="text-xs text-zinc-500">{r.kind === 'movie' ? 'Movies' : 'Series'} · {actionLabel(r, ov)}</div>
        </div>
      </div>
      <div className="mt-4 flex items-end gap-4">
        <div>
          <div className="text-3xl font-semibold tabular-nums">{r.queued ?? 0}</div>
          <div className="text-xs text-zinc-400">{r.action === 'nothing' ? 'match' : 'waiting'} · {formatBytes(r.queued_size) || '0 B'}</div>
        </div>
        <div className="ml-auto text-right text-xs text-zinc-500">
          {r.action !== 'nothing' && left != null && <div className={clsx(left <= 3 && 'text-amber-300')}>{left <= 0 ? 'Next removal on the next run' : `First removal in ${left} day${left === 1 ? '' : 's'}`}</div>}
          {r.last_run ? <div>Checked {new Date(r.last_run).toLocaleString('sv-SE', { dateStyle: 'short', timeStyle: 'short' })}</div> : <div>Not run yet</div>}
          {r.plex_collection ? <div>Plex collection “{r.collection_title || r.name}”</div> : null}
        </div>
      </div>
      <div className="mt-3 flex gap-2 border-t border-zinc-800 pt-3 text-xs">
        <button onClick={() => setParams({ rule: String(r.id) })} className="rounded-md border border-zinc-700 px-2.5 py-1 hover:border-zinc-500">Open</button>
        <button onClick={() => setParams({ edit: String(r.id) })} className="inline-flex items-center gap-1 rounded-md border border-zinc-700 px-2.5 py-1 hover:border-zinc-500"><Pencil size={12} />Edit</button>
        <button onClick={() => run.mutate()} disabled={run.isPending} className="inline-flex items-center gap-1 rounded-md border border-zinc-700 px-2.5 py-1 hover:border-zinc-500"><Play size={12} />{run.isPending ? 'Running…' : 'Run now'}</button>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- editor

function Favourites({ fav }: { fav: { stars: number; tags: string[] } }) {
  const qc = useQueryClient()
  const save = useMutation({
    mutationFn: (v: { stars: number; tags: string[] }) => api('/settings', { method: 'PUT', json: { cleanup_favourites: v } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['cleanup'] }); qc.invalidateQueries({ queryKey: ['cleanup-preview'] }) },
  })
  return (
    <div className="mt-1 flex flex-wrap items-center gap-1.5 pl-1 text-xs text-zinc-500" title="Applies to every rule">
      Locked as final, rated at least
      <input type="number" min={0} max={5} step={0.5} defaultValue={fav.stars} key={'st' + fav.stars}
        onBlur={(e) => Number(e.target.value) !== fav.stars && save.mutate({ ...fav, stars: Number(e.target.value) })}
        className="w-14 rounded border border-zinc-700 bg-zinc-950 px-1.5 py-0.5 text-right text-zinc-100" />
      stars in Plex, or tagged
      <input defaultValue={fav.tags.join(', ')} key={'tg' + fav.tags.join()}
        onBlur={(e) => { const tags = e.target.value.split(',').map((t) => t.trim()).filter(Boolean); if (tags.join() !== fav.tags.join()) save.mutate({ ...fav, tags }) }}
        className="w-32 rounded border border-zinc-700 bg-zinc-950 px-1.5 py-0.5 text-zinc-100" />
      in Radarr/Sonarr
    </div>
  )
}

function Editor({ ov, draft, setDraft, close }: { ov: Overview; draft: Rule; setDraft: (r: Rule) => void; close: () => void }) {
  const qc = useQueryClient()
  const fields = ov.fields.filter((f) => f.kinds.includes(draft.kind))
  const groups = [...new Set(fields.map((f) => f.group))]
  const [debounced, setDebounced] = useState(draft)
  useEffect(() => { const t = setTimeout(() => setDebounced(draft), 400); return () => clearTimeout(t) }, [draft])
  const pv = useQuery({ queryKey: ['cleanup-preview', JSON.stringify({ k: debounced.kind, s: debounced.sections, p: debounced.protect_final, id: debounced.id,
    keep: debounced.keep_ids, unkeep: debounced.unkeep_ids })],
    queryFn: () => api<Preview>('/cleanup/preview', { method: 'POST', json: debounced }), placeholderData: (prev) => prev })
  const toggleKeep = (m: Match) => {
    if (m.final) return
    const keep = new Set(draft.keep_ids ?? []), unkeep = new Set(draft.unkeep_ids ?? [])
    if (m.kept) { keep.delete(m.id); unkeep.add(m.id) } else { unkeep.delete(m.id); keep.add(m.id) }
    const next = { ...draft, keep_ids: [...keep], unkeep_ids: [...unkeep] }
    setDraft(next); setDebounced(next)
  }
  const save = useMutation({ mutationFn: () => api<Rule>('/cleanup/rules', { method: 'POST', json: draft }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['cleanup'] }); close() } })
  const del = useMutation({ mutationFn: () => api(`/cleanup/rules/${draft.id}`, { method: 'DELETE' }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['cleanup'] }); close() } })
  const set = (p: Partial<Rule>) => setDraft({ ...draft, ...p })
  const setSec = (i: number, s: Section | null) => set({ sections: s ? draft.sections.map((x, k) => k === i ? s : x) : draft.sections.filter((_, k) => k !== i) })
  const fieldOf = (key: string) => ov.fields.find((f) => f.key === key)
  return (
    <div className="px-8 py-6">
      <div className="flex items-center gap-3">
        <button onClick={close} className="text-sm text-zinc-400 hover:text-zinc-100">← Clean-up</button>
        <h1 className="text-2xl font-semibold">{draft.id ? 'Edit rule' : 'New rule'}</h1>
      </div>
      <div className="mt-5 grid gap-6">
        <div className="max-w-5xl space-y-5">
          <div className="flex flex-wrap gap-3">
            <input value={draft.name} onChange={(e) => set({ name: e.target.value })} placeholder="Name, e.g. Old and poorly rated"
              className="min-w-[18rem] flex-1 rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm" />
            <div className="flex rounded-lg border border-zinc-700 p-0.5 text-sm">
              {(['movie', 'show'] as const).map((k) => (
                <button key={k} onClick={() => set({ kind: k })} className={clsx('rounded-md px-3 py-1.5', draft.kind === k ? 'bg-zinc-700 text-zinc-100' : 'text-zinc-400')}>{k === 'movie' ? 'Movies' : 'Series'}</button>
              ))}
            </div>
          </div>

          <div className="space-y-3">
            {draft.sections.map((sec, si) => (
              <div key={si}>
                {si > 0 && <JoinPick value={sec.join ?? 'and'} onChange={(j) => setSec(si, { ...sec, join: j })} big />}
                <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-3">
                  <div className="mb-2 flex items-center text-xs text-zinc-500">
                    <span>Section {si + 1}</span>
                    {draft.sections.length > 1 && <button onClick={() => setSec(si, null)} className="ml-auto hover:text-red-300"><X size={14} /></button>}
                  </div>
                  {sec.rules.map((c, ci) => {
                    const f = fieldOf(c.field)
                    const ops = ov.ops[f?.type ?? 'number'] ?? []
                    const needs = !['set', 'unset', 'true', 'false'].includes(c.op)
                    const upd = (p: Partial<Cond>) => setSec(si, { ...sec, rules: sec.rules.map((x, k) => k === ci ? { ...x, ...p } : x) })
                    return (
                      <div key={ci}>
                        {ci > 0 && <JoinPick value={c.join ?? 'and'} onChange={(j) => upd({ join: j })} />}
                        <div className="flex flex-wrap items-center gap-2">
                          <select value={c.field} onChange={(e) => { const nf = fieldOf(e.target.value); upd({ field: e.target.value, op: (ov.ops[nf?.type ?? 'number'] ?? [])[0]?.key, value: '' }) }}
                            className="min-w-[14rem] flex-1 rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1.5 text-sm">
                            {groups.map((g) => <optgroup key={g} label={g}>{fields.filter((x) => x.group === g).map((x) => <option key={x.key} value={x.key}>{x.label}</option>)}</optgroup>)}
                          </select>
                          <select value={c.op} onChange={(e) => upd({ op: e.target.value })} className="rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1.5 text-sm">
                            {ops.map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}
                          </select>
                          {needs && (
                            <input value={c.value ?? ''} onChange={(e) => upd({ value: e.target.value })}
                              type={f?.type === 'date' && ['before', 'after'].includes(c.op) ? 'date' : 'text'}
                              placeholder={f?.type === 'list' && ['any', 'none'].includes(c.op) ? 'comma separated' : f?.type === 'date' ? 'days' : ''}
                              className="w-40 rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1.5 text-sm" />
                          )}
                          <button onClick={() => setSec(si, { ...sec, rules: sec.rules.filter((_, k) => k !== ci) })} className="text-zinc-500 hover:text-red-300"><X size={14} /></button>
                        </div>
                      </div>
                    )
                  })}
                  <button onClick={() => setSec(si, { ...sec, rules: [...sec.rules, { field: fields[0].key, op: ov.ops[fields[0].type][0].key, join: 'and' }] })}
                    className="mt-2 inline-flex items-center gap-1 text-xs text-zinc-400 hover:text-zinc-100"><Plus size={12} />Condition</button>
                </div>
              </div>
            ))}
            <button onClick={() => set({ sections: [...draft.sections, { join: 'or', rules: [{ field: fields[0].key, op: ov.ops[fields[0].type][0].key }] }] })}
              className="inline-flex items-center gap-1 text-xs text-zinc-400 hover:text-zinc-100"><Plus size={12} />Section</button>
            <p className="text-xs text-zinc-500">AND binds before OR: “a AND b OR c” means (a AND b) OR c. A value a title doesn't have never matches, except “has no value”.</p>
          </div>

          <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4 text-sm">
            <div className="font-medium text-zinc-200">What happens</div>
            <div className="mt-3 grid gap-3 md:grid-cols-2">
              <label className="block">
                <span className="text-xs text-zinc-400">Action, carried out by {draft.kind === 'movie' ? 'Radarr' : 'Sonarr'}</span>
                <select value={draft.action} onChange={(e) => set({ action: e.target.value })} className="mt-1 w-full rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1.5">
                  {Object.entries(ov.actions).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                </select>
              </label>
              <label className="block">
                <span className="text-xs text-zinc-400">Waiting time after a title first matches</span>
                <div className="mt-1 flex items-center gap-2">
                  <input type="number" min={0} value={draft.days} onChange={(e) => set({ days: Number(e.target.value) })} className="w-24 rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1.5" />
                  <span className="text-zinc-500">days</span>
                </div>
              </label>
              <Toggle on={!!draft.list_exclusion} set={(v) => set({ list_exclusion: v })} label={`Add to ${draft.kind === 'movie' ? 'Radarr' : 'Sonarr'}'s import list exclusions`} hint="So import lists don't add it again." />
              <label className="block">
                <span className="text-xs text-zinc-400">At most per run</span>
                <input type="number" min={1} value={draft.max_per_run} onChange={(e) => set({ max_per_run: Number(e.target.value) })} className="mt-1 w-24 rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1.5" />
              </label>
              <div>
                <Toggle on={!!draft.protect_final} set={(v) => set({ protect_final: v })} label="Never touch favourites" />
                <Favourites fav={ov.favourites} />
              </div>
              <Toggle on={!!draft.plex_collection} set={(v) => set({ plex_collection: v })} label="Show the queue as a collection in Plex" hint="Like Maintainerr's “Leaving soon”, on the home screen." />
              {!!draft.plex_collection && (
                <input value={draft.collection_title ?? ''} onChange={(e) => set({ collection_title: e.target.value })} placeholder={`Collection name (${draft.name || 'Leaving soon'})`}
                  className="rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1.5" />
              )}
            </div>
            {draft.action !== 'nothing' && (
              <p className="mt-3 text-xs text-amber-300/90">
                {draft.days === 0 ? 'Titles are handled on the first run after they match. ' : `Titles that still match after ${draft.days} days are handled on the next run. `}
                Titles not in {draft.kind === 'movie' ? 'Radarr' : 'Sonarr'} are never deleted.
              </p>
            )}
          </div>

          <div className="flex items-center gap-2">
            <button onClick={() => save.mutate()} disabled={save.isPending || !draft.name.trim()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-amber-500 px-3 py-2 text-sm font-medium text-zinc-950 hover:bg-amber-400 disabled:opacity-50"><Check size={15} />Save</button>
            <button onClick={close} className="rounded-lg border border-zinc-700 px-3 py-2 text-sm hover:border-zinc-500">Cancel</button>
            {draft.id && <button onClick={() => setDraft({ ...draft, id: undefined, name: `${draft.name} (copy)` })} className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 px-3 py-2 text-sm hover:border-zinc-500"><Copy size={14} />Copy</button>}
            {draft.id && <button onClick={() => confirm(`Delete the rule “${draft.name}”? Titles are not touched.`) && del.mutate()} className="ml-auto inline-flex items-center gap-1 text-sm text-zinc-500 hover:text-red-300"><Trash2 size={14} />Delete rule</button>}
            {save.error && <span className="text-sm text-red-300">{(save.error as Error).message}</span>}
          </div>
        </div>

        <section>
          <div className="flex flex-wrap items-end gap-x-4 gap-y-1">
            <h2 className="text-lg font-semibold">Matches now</h2>
            {pv.data && (
              <span className="pb-0.5 text-sm text-zinc-400">
                <span className="text-zinc-100">{pv.data.count}</span> of {pv.data.of} would go · {formatBytes(pv.data.size) || '0 B'}
                {pv.data.protected > 0 && <span className="text-zinc-500"> · {pv.data.protected} kept or favourites</span>}
                {pv.data.not_in_arr > 0 && <span className="text-zinc-500"> · {pv.data.not_in_arr} not in {draft.kind === 'movie' ? 'Radarr' : 'Sonarr'} (never deleted)</span>}
              </span>
            )}
            <span className="pb-0.5 text-xs text-zinc-500">Click a poster to keep it; click again to let it go. Saved with the rule.</span>
          </div>
          {!pv.data ? <p className="mt-3 text-sm text-zinc-500">Checking…</p>
            : <PosterGrid items={pv.data.items} onToggle={(m) => toggleKeep(m)} kindName={draft.kind === 'movie' ? 'Radarr' : 'Sonarr'} />}
        </section>
      </div>
    </div>
  )
}

function JoinPick({ value, onChange, big }: { value: 'and' | 'or'; onChange: (v: 'and' | 'or') => void; big?: boolean }) {
  return (
    <div className={clsx('flex', big ? 'my-2 justify-center' : 'my-1 ml-2')}>
      <div className="flex rounded-md border border-zinc-700 p-0.5 text-[11px] font-semibold">
        {(['and', 'or'] as const).map((j) => (
          <button key={j} onClick={() => onChange(j)} className={clsx('rounded px-2 py-0.5 uppercase', value === j ? 'bg-amber-500/20 text-amber-200' : 'text-zinc-500')}>{j}</button>
        ))}
      </div>
    </div>
  )
}

function Toggle({ on, set, label, hint }: { on: boolean; set: (v: boolean) => void; label: string; hint?: string }) {
  return (
    <label className="flex cursor-pointer items-start gap-2">
      <input type="checkbox" checked={on} onChange={(e) => set(e.target.checked)} className="mt-0.5 accent-amber-500" />
      <span><span className="text-zinc-300">{label}</span>{hint && <span className="block text-xs text-zinc-500">{hint}</span>}</span>
    </label>
  )
}

// ---------------------------------------------------------------- one rule: queue, kept, history

function RuleView({ ov, id, close, edit }: { ov: Overview; id: number; close: () => void; edit: () => void }) {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['cleanup-rule', id], queryFn: () => api<{ rule: Rule; items: Match[]; kept: { item_id: number; title: string; year?: number; rule_id: number | null; at: string }[]; history: History[] }>(`/cleanup/rules/${id}`) })
  const [tab, setTab] = useState<'queue' | 'kept' | 'history'>('queue')
  const [sel, setSel] = useState<Set<number>>(new Set())
  const [confirming, setConfirming] = useState(false)
  const r = q.data?.rule
  const [action, setAction] = useState<string>('delete')
  const [excl, setExcl] = useState(true)
  useEffect(() => { if (r) { setAction(r.action === 'nothing' ? 'delete' : r.action); setExcl(!!r.list_exclusion) } }, [r?.id])
  const refresh = () => { qc.invalidateQueries({ queryKey: ['cleanup-rule', id] }); qc.invalidateQueries({ queryKey: ['cleanup'] }) }
  const keep = useMutation({ mutationFn: (v: { item_id: number; keep: boolean; all?: boolean }) => api('/cleanup/keep', { method: 'POST', json: { item_id: v.item_id, keep: v.keep, rule_id: v.all ? null : id } }), onSuccess: refresh })
  const remove = useMutation({ mutationFn: (ids: number[]) => api(`/cleanup/rules/${id}/remove`, { method: 'POST', json: { item_ids: ids, action, list_exclusion: excl } }),
    onSuccess: () => { setSel(new Set()); setConfirming(false); setTimeout(refresh, 2500) } })
  const run = useMutation({ mutationFn: () => api(`/cleanup/rules/${id}/run`, { method: 'POST' }), onSuccess: () => setTimeout(refresh, 2500) })
  const items = q.data?.items ?? []
  const waiting = items.filter((m) => !m.kept)
  const keptItems = items.filter((m) => m.kept)
  const chosen = waiting.filter((m) => sel.has(m.id))
  const selSize = chosen.reduce((n, m) => n + (m.size ?? 0), 0)
  const arr = r?.kind === 'show' ? 'Sonarr' : 'Radarr'
  const all = useMemo(() => waiting.length > 0 && waiting.every((m) => sel.has(m.id)), [waiting, sel])
  if (!r) return <div className="px-8 py-6 text-zinc-500">Loading…</div>
  return (
    <div className="px-8 py-6">
      <div className="flex flex-wrap items-center gap-3">
        <button onClick={close} className="text-sm text-zinc-400 hover:text-zinc-100">← Clean-up</button>
        <h1 className="text-2xl font-semibold">{r.name}</h1>
        <span className="text-sm text-zinc-500">{r.kind === 'movie' ? 'Movies' : 'Series'} · {actionLabel(r, ov)}</span>
        <div className="ml-auto flex gap-2 text-sm">
          <button onClick={() => run.mutate()} disabled={run.isPending} className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 px-3 py-1.5 hover:border-zinc-500"><Play size={14} />{run.isPending ? 'Running…' : 'Run now'}</button>
          <button onClick={edit} className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 px-3 py-1.5 hover:border-zinc-500"><Pencil size={14} />Edit</button>
        </div>
      </div>
      <div className="mt-5 flex items-center gap-1.5 text-sm">
        {([['queue', `${r.action === 'nothing' ? 'Matches' : 'Waiting'} ${waiting.length}`], ['kept', `Kept ${q.data?.kept.length ?? 0}`], ['history', `History ${q.data?.history.length ?? 0}`]] as const).map(([k, l]) => (
          <button key={k} onClick={() => setTab(k)} className={clsx('rounded-full border px-3 py-1', tab === k ? 'border-amber-500/50 bg-amber-500/10 text-amber-200' : 'border-zinc-800 text-zinc-400')}>{l}</button>
        ))}
        {tab === 'queue' && waiting.length > 0 && (
          <div className="ml-auto flex items-center gap-2 text-xs">
            <label className="flex items-center gap-1.5 text-zinc-400">
              <input type="checkbox" checked={all} onChange={(e) => setSel(e.target.checked ? new Set(waiting.map((m) => m.id)) : new Set())} className="accent-amber-500" />Select all
            </label>
            {sel.size > 0 && !confirming && (
              <button onClick={() => setConfirming(true)} className="inline-flex items-center gap-1 rounded-lg bg-red-500/90 px-3 py-1.5 font-medium text-white hover:bg-red-500"><Eraser size={13} />Handle {sel.size} now</button>
            )}
          </div>
        )}
      </div>
      {confirming && (
        <div className="mt-3 rounded-xl border border-red-500/40 bg-red-500/5 p-4 text-sm">
          <div className="font-medium text-red-200">{chosen.length} title{chosen.length === 1 ? '' : 's'} · {formatBytes(selSize)}</div>
          <div className="mt-2 flex flex-wrap items-center gap-3">
            <select value={action} onChange={(e) => setAction(e.target.value)} className="rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1.5">
              {Object.entries(ov.actions).filter(([k]) => k !== 'nothing').map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            <Toggle on={excl} set={setExcl} label={`Add to ${arr}'s import list exclusions`} />
          </div>
          <p className="mt-2 text-xs text-zinc-400">{arr} carries it out right away; deleted files can't be brought back from Curatarr.</p>
          <div className="mt-3 flex gap-2">
            <button onClick={() => remove.mutate(chosen.map((m) => m.id))} disabled={remove.isPending} className="rounded-lg bg-red-500 px-3 py-1.5 font-medium text-white hover:bg-red-400">Yes, {action === 'unmonitor' ? 'unmonitor' : 'remove'} {chosen.length}</button>
            <button onClick={() => setConfirming(false)} className="rounded-lg border border-zinc-700 px-3 py-1.5 hover:border-zinc-500">Cancel</button>
          </div>
        </div>
      )}
      {tab === 'queue' && (
        <>
          <p className="mt-3 text-xs text-zinc-500">
            Click a poster to keep it (this rule never touches it again); click a kept one to let it go.
            Tick the box in the corner to pick titles to handle now.
          </p>
          {waiting.length === 0 && !keptItems.length
            ? <p className="py-10 text-center text-sm text-zinc-500">{r.last_run ? 'Nothing matches right now.' : 'Run the rule to fill this list.'}</p>
            : <PosterGrid items={[...waiting, ...keptItems]} kindName={arr} showDue={r.action !== 'nothing'}
                onToggle={(m) => keep.mutate({ item_id: m.id, keep: !m.kept, all: m.kept_everywhere })}
                selected={sel} onSelect={(m, on) => { const n = new Set(sel); on ? n.add(m.id) : n.delete(m.id); setSel(n) }} />}
        </>
      )}
      {tab === 'kept' && (
        <div className="mt-4 divide-y divide-zinc-800/70 border-y border-zinc-800/70">
          {(q.data?.kept ?? []).map((k) => (
            <div key={`${k.item_id}-${k.rule_id}`} className="flex items-center gap-3 py-2.5 text-sm">
              <Shield size={14} className="text-emerald-400" />
              <Link to={`/item/${k.item_id}`} className="hover:text-amber-400">{k.title}</Link>{k.year && <span className="text-xs text-zinc-500">({k.year})</span>}
              <span className="text-xs text-zinc-500">{k.rule_id ? 'from this rule' : 'from every rule'} · {k.at.slice(0, 10)}</span>
              <button onClick={() => keep.mutate({ item_id: k.item_id, keep: false, all: !k.rule_id })} className="ml-auto rounded-md border border-zinc-700 px-2.5 py-1 text-xs hover:border-zinc-500">Stop keeping</button>
            </div>
          ))}
          {!q.data?.kept.length && <p className="py-6 text-center text-sm text-zinc-500">Nothing kept. Use Keep on a title to protect it from this rule.</p>}
        </div>
      )}
      {tab === 'history' && <HistoryList rows={q.data?.history ?? []} />}
    </div>
  )
}

function HistoryList({ rows }: { rows: History[] }) {
  return (
    <div className="mt-4 divide-y divide-zinc-800/70 border-y border-zinc-800/70">
      {rows.map((h) => (
        <div key={h.id} className="flex items-center gap-3 py-2.5 text-sm">
          {h.ok ? <Check size={14} className="text-emerald-400" /> : <X size={14} className="text-red-400" />}
          <span className="w-32 shrink-0 text-xs text-zinc-500">{new Date(h.at).toLocaleString('sv-SE', { dateStyle: 'short', timeStyle: 'short' })}</span>
          <span className="min-w-0 flex-1 truncate">{h.title} {h.year && <span className="text-xs text-zinc-500">({h.year})</span>}
            <span className="ml-2 text-xs text-zinc-400">{h.detail}</span></span>
          <span className="text-xs text-zinc-500">{formatBytes(h.size)} · {h.by === 'you' ? 'by you' : 'by the rule'}</span>
        </div>
      ))}
      {rows.length === 0 && <p className="py-6 text-center text-sm text-zinc-500">Nothing handled yet.</p>}
    </div>
  )
}

// ---------------------------------------------------------------- posters, like the Movies page

function PosterGrid({ items, onToggle, kindName, showDue, selected, onSelect }: {
  items: Match[]; onToggle: (m: Match) => void; kindName: string; showDue?: boolean
  selected?: Set<number>; onSelect?: (m: Match, on: boolean) => void
}) {
  return (
    <div className="mt-4 grid grid-cols-[repeat(auto-fill,minmax(150px,1fr))] gap-5">
      {items.map((m) => <Poster key={m.id} m={m} onToggle={onToggle} kindName={kindName} showDue={showDue}
        selected={selected?.has(m.id)} onSelect={onSelect} />)}
    </div>
  )
}

function Poster({ m, onToggle, kindName, showDue, selected, onSelect }: {
  m: Match; onToggle: (m: Match) => void; kindName: string; showDue?: boolean; selected?: boolean; onSelect?: (m: Match, on: boolean) => void
}) {
  const [err, setErr] = useState(false)
  const out = m.kept || m.final
  const left = daysLeft(m.due)
  return (
    <div className="group relative">
      <button onClick={() => onToggle(m)} disabled={m.final} title={m.final ? `A favourite (${m.protected_why ?? 'locked as final'}): never touched` : m.kept ? 'Kept – click to let it go' : `${m.reasons.join('\n')}\n\nClick to keep`}
        className={clsx('relative block aspect-[2/3] w-full overflow-hidden rounded-xl bg-zinc-900 text-left ring-1 transition',
          selected ? 'ring-2 ring-red-500' : out ? 'ring-emerald-500/40' : 'ring-zinc-800 hover:ring-2 hover:ring-amber-500/70', m.final && 'cursor-default')}>
        {!err
          ? <img src={imageUrl(m.id, 300)} loading="lazy" onError={() => setErr(true)} alt=""
              className={clsx('h-full w-full object-cover transition duration-300', out ? 'opacity-35 grayscale' : 'group-hover:scale-[1.03]')} />
          : <div className="flex h-full items-center justify-center p-3 text-center text-sm text-zinc-500">{m.title}</div>}
        {out && (
          <div className="absolute inset-0 flex items-center justify-center">
            <span className={clsx('inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-semibold', m.final ? 'bg-zinc-800 text-zinc-300' : 'bg-emerald-500/90 text-zinc-950')}>
              <Shield size={12} />{m.final ? 'Final' : m.kept_everywhere ? 'Kept (all rules)' : 'Kept'}
            </span>
          </div>
        )}
        <div className="absolute right-1.5 top-1.5 flex flex-col items-end gap-1">
          {m.size ? <Chip>{formatBytes(m.size)}</Chip> : null}
          {m.resolution && <Chip>{m.resolution}</Chip>}
        </div>
        {!out && (
          <div className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/90 via-black/60 to-transparent p-2 pt-8 text-[11px] leading-tight text-zinc-200">
            {m.reasons.slice(0, 2).map((r, i) => <div key={i} className="truncate">{r}</div>)}
            {!m.in_arr && <div className="text-amber-300">Not in {kindName}</div>}
            {showDue && left != null && <div className={clsx('font-semibold', left <= 3 ? 'text-red-300' : 'text-amber-200')}>{left <= 0 ? 'Goes on the next run' : `Goes in ${left} day${left === 1 ? '' : 's'}`}</div>}
          </div>
        )}
      </button>
      {onSelect && !out && (
        <input type="checkbox" checked={!!selected} onChange={(e) => onSelect(m, e.target.checked)} title="Pick to handle now"
          className={clsx('absolute left-2 top-2 z-10 h-4 w-4 accent-red-500 transition', selected ? 'opacity-100' : 'opacity-0 group-hover:opacity-100')} />
      )}
      <div className="mt-2 px-0.5">
        <Link to={`/item/${m.id}`} target="_blank" className="block truncate text-sm font-medium text-zinc-200 hover:text-amber-400">{m.title}</Link>
        <div className="flex items-center gap-2 text-xs text-zinc-500">
          <span>{m.year ?? ''}</span>
          {m.imdb != null && <span className="text-zinc-400" title={`IMDb${m.votes != null ? `, ${m.votes.toLocaleString('sv-SE')} votes` : ''}`}>IMDb {m.imdb}{m.votes != null ? ` · ${m.votes >= 1000 ? `${Math.round(m.votes / 1000)}k` : m.votes}` : ''}</span>}
        </div>
      </div>
    </div>
  )
}

function Chip({ children }: { children: React.ReactNode }) {
  return <span className="rounded bg-black/70 px-1.5 py-0.5 text-[10px] font-semibold text-zinc-200 backdrop-blur">{children}</span>
}
