import type { EvtDaemonTriggered } from '@/types/api'

// `daemon.triggered` is sent for every start of a daemon. Only two kinds are worth a row in the notification list: a run the user queued
// (they may be waiting for it) and a scheduled run (`source: 'schedule'`). A start the user made is on screen already, and a webhook, event
// or agent start is not something they waited for. A queued run reports the source it was queued with, so it is recognised by its id.

const KEY = 'eva_queued_runs'
const MAX = 20

const readQueued = (): string[] => {
  try { const v = JSON.parse(localStorage.getItem(KEY) ?? '[]'); return Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : [] } catch { return [] }
}

/** The run the user queued: its start is announced later, possibly after a reload. */
export function rememberQueued(executionId: string): void {
  try { localStorage.setItem(KEY, JSON.stringify([...readQueued().filter(x => x !== executionId), executionId].slice(-MAX))) } catch { /* not kept */ }
}
function takeQueued(executionId: string): boolean {
  const all = readQueued()
  if (!all.includes(executionId)) return false
  try { localStorage.setItem(KEY, JSON.stringify(all.filter(x => x !== executionId))) } catch { /* not kept */ }
  return true
}

/** Which row, if any, a start earns in the notification list. */
export function startNotice(evt: EvtDaemonTriggered): 'queued' | 'scheduled' | null {
  if (takeQueued(evt.execution_id)) return 'queued'
  return evt.source === 'schedule' ? 'scheduled' : null
}
