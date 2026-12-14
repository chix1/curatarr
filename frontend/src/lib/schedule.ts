export type Schedule = { type: 'interval'; hours: number } | { type: 'daily'; time: string } | { type: 'weekly'; time: string; days: number[] }
export type Automation = { id: number; name: string; job_type: string; schedule: Schedule; enabled: number; last_run?: string; last_job_id?: number; next_run?: string }
export type JobType = { id: string; label: string; description: string; details?: string | null; touches_disks: boolean }

export const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

export function describeSchedule(s: Schedule) {
  if (s.type === 'interval') return `Every ${s.hours} h`
  if (s.type === 'daily') return `Daily at ${s.time}`
  return `${s.days.map((d) => DAYS[d]).join(', ')} at ${s.time}`
}

export function whenShort(ts?: string) {
  if (!ts) return '–'
  return new Date(ts).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' })
}
