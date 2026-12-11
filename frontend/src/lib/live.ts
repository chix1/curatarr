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
        if (id) qc.invalidateQueries({ queryKey: ['item', id] })
        qc.invalidateQueries({ queryKey: ['items'] })
      })
      es.addEventListener('library', () => {
        qc.invalidateQueries({ queryKey: ['plex-sections'] })
        qc.invalidateQueries({ queryKey: ['items'] })
        qc.invalidateQueries({ queryKey: ['item'] })
        qc.invalidateQueries({ queryKey: ['stats'] })
      })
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
    return () => { window.clearTimeout(retry); es?.close() }
  }, [qc])

  return connected
}

function onJob(qc: QueryClient, job: Job) {
  qc.setQueryData<Job[]>(['jobs'], (old) => {
    if (!old) return old
    const rest = old.filter((j) => j.id !== job.id)
    return [job, ...rest].sort((a, b) => b.id - a.id)
  })
  if (job.status !== 'running') {
    qc.invalidateQueries({ queryKey: ['stats'] })
  }
}

function onActivity(qc: QueryClient, a: Activity) {
  for (const [key, data] of qc.getQueriesData<Activity[]>({ queryKey: ['activity'] })) {
    if (!data) continue
    const scope = key[1] as number | undefined
    if (scope !== undefined && scope !== null && a.item_id !== scope) {
      // Could belong to an episode of this show; let the server decide.
      if (a.item_id) qc.invalidateQueries({ queryKey: key })
      continue
    }
    if (data.some((x) => x.id === a.id)) continue
    qc.setQueryData(key, [a, ...data].slice(0, 300))
  }
}
