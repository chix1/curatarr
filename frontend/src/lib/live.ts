import { useEffect, useState } from 'react'
import { useQueryClient, type QueryClient } from '@tanstack/react-query'
import type { Activity, Job } from './api'

/** One EventSource for the whole app. Server events update or invalidate cached queries,
 *  so every view stays current without refresh buttons. */
export function useLiveEvents() {
  const qc = useQueryClient()
  const [connected, setConnected] = useState(false)

  useEffect(() => {
    let es: EventSource | null = null
    let retry: number | undefined
    let wasConnected = false
    // Coalesce bursts (a scan can report many changes per second) into one refetch.
    const pending = new Set<string>()
    let timer: number | undefined
    const invalidate = (...keys: string[]) => {
      keys.forEach((k) => pending.add(k))
      if (timer) return
      timer = window.setTimeout(() => {
        timer = undefined
        for (const k of pending) qc.invalidateQueries({ queryKey: JSON.parse(k) })
        pending.clear()
      }, 1000)
    }

    const open = () => {
      es = new EventSource('/api/events')
      es.onopen = () => {
        setConnected(true)
        // Anything could have changed while we were disconnected.
        if (wasConnected) qc.invalidateQueries()
        wasConnected = true
      }
      es.onerror = () => {
        setConnected(false)
        es?.close()
        retry = window.setTimeout(open, 3000)
      }
      es.addEventListener('job', (e) => onJob(qc, JSON.parse((e as MessageEvent).data)))
      es.addEventListener('activity', (e) => onActivity(qc, JSON.parse((e as MessageEvent).data)))
      es.addEventListener('item', (e) => {
        const { id } = JSON.parse((e as MessageEvent).data)
        if (id) invalidate(JSON.stringify(['item', id]), JSON.stringify(['item-subs', id]), JSON.stringify(['bazarr', id]), JSON.stringify(['subfix', id]),
          JSON.stringify(['subclean', id]), JSON.stringify(['translate', id]), JSON.stringify(['strip', id]), JSON.stringify(['goal', id]))
        invalidate('["items"]', '["subclean-overview"]', '["subfix-review"]', '["translate-overview"]', '["strip-overview"]', '["cleanup"]', '["autofix"]', '["curate"]', '["goals"]')
      })
      es.addEventListener('library', () => {
        invalidate('["plex-sections"]', '["items"]', '["item"]', '["stats"]',
          '["item-subs"]', '["subfix"]', '["subs"]', '["subs-overview"]', '["subsources"]', '["subs-activity"]', '["subclean"]', '["subclean-overview"]')
      })
      es.addEventListener('automations', () => invalidate('["automations"]'))
      es.addEventListener('connections', () => {
        qc.invalidateQueries({ queryKey: ['connections'] })
        qc.invalidateQueries({ queryKey: ['status'] })
      })
      es.addEventListener('settings', () => {
        qc.invalidateQueries({ queryKey: ['settings'] })
        qc.invalidateQueries({ queryKey: ['plex-sections'] })
        qc.invalidateQueries({ queryKey: ['items'] })
        qc.invalidateQueries({ queryKey: ['stats'] })
      })
    }
    open()
    return () => { window.clearTimeout(retry); window.clearTimeout(timer); es?.close() }
  }, [qc])

  return connected
}

function onJob(qc: QueryClient, job: Job) {
  if (!qc.getQueryData<Job[]>(['jobs'])?.some((j) => j.id === job.id)) qc.invalidateQueries({ queryKey: ['automations', 'calendar'] })
  qc.setQueryData<Job[]>(['jobs'], (old) => {
    if (!old) return old
    const rest = old.filter((j) => j.id !== job.id)
    return [job, ...rest].sort((a, b) => b.id - a.id)
  })
  if (job.status !== 'running' && job.status !== 'paused') {
    qc.invalidateQueries({ queryKey: ['stats'] })
    qc.invalidateQueries({ queryKey: ['automations'] })
    qc.invalidateQueries({ queryKey: ['inbox'] })
  }
}

function onActivity(qc: QueryClient, a: Activity) {
  for (const [key, data] of qc.getQueriesData<Activity[]>({ queryKey: ['activity'] })) {
    if (!data) continue
    const scope = key[1] as number | undefined
    if (key[2]) { if (a.job_id === key[2]) qc.setQueryData(key, [a, ...data].slice(0, 300)); continue }
    if (scope !== undefined && scope !== null && a.item_id !== scope) {
      // Could belong to an episode of this show; let the server decide.
      if (a.item_id) qc.invalidateQueries({ queryKey: key })
      continue
    }
    if (data.some((x) => x.id === a.id)) continue
    qc.setQueryData(key, [a, ...data].slice(0, 300))
  }
}
