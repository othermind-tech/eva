import type { DaemonRunStatus } from '@/types/api'
import { serverTime } from '@/lib/serverTime'

// Trigger button state shared between DaemonListCard and DaemonEditView's
// "Run now" action.
export type DaemonTriggerState = 'idle' | 'loading' | 'ok' | 'error'

/** Runs by itself: an interval or clock times. */
export const isScheduled = (d: { run_interval_seconds?: number | null; schedule_cron?: string | null } | null | undefined): boolean =>
  !!(d && (d.run_interval_seconds || d.schedule_cron))

/** How often a daemon runs, in words. */
export function scheduleLabel(d: { run_interval_seconds?: number | null; schedule_cron?: string | null; schedule_text?: string | null }): string {
  return d.schedule_cron ? (d.schedule_text || d.schedule_cron) : formatInterval(d.run_interval_seconds)
}

/** "5 h" / "20 min" for a late start. */
export function lateText(seconds: number): string {
  if (seconds < 3600) return `${Math.max(1, Math.round(seconds / 60))} min`
  if (seconds < 86400) return `${Math.round(seconds / 360) / 10} h`.replace('.0 h', ' h')
  return `${Math.round(seconds / 8640) / 10} days`.replace('.0 days', ' days')
}

const SKIP_REASONS: Record<string, string> = {
  previous_run_in_progress: 'the previous run was still going',
  missed_longer_than_window: 'it was missed by more than 7 days, so it was dropped',
}
export const skipReason = (reason: string): string => SKIP_REASONS[reason] ?? reason

/** The skipped time, in the daemon's own zone. */
export function skipSlot(slot: string, zone?: string | null): string {
  const d = serverTime(slot)
  if (Number.isNaN(d.getTime())) return slot
  try { return d.toLocaleString([], { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', ...(zone ? { timeZone: zone } : {}) }) } catch { return d.toLocaleString() }
}

export function formatInterval(seconds: number | null | undefined): string {
  if (!seconds) return 'Manual only'
  if (seconds < 60)    return `every ${seconds}s`
  if (seconds < 3600)  return `every ${Math.round(seconds / 60)}m`
  if (seconds < 86400) return `every ${Math.round(seconds / 3600)}h`
  return `every ${Math.round(seconds / 86400)}d`
}

export function formatRelativeTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d    = serverTime(iso)
  const now  = new Date()
  const diff = d.getTime() - now.getTime()
  const abs  = Math.abs(diff)
  const mins  = Math.round(abs / 60_000)
  const hrs   = Math.round(abs / 3_600_000)
  const days  = Math.round(abs / 86_400_000)
  if (abs < 60_000)     return diff > 0 ? 'in a moment' : 'just now'
  if (abs < 3_600_000)  return diff > 0 ? `in ${mins}m`  : `${mins}m ago`
  if (abs < 86_400_000) return diff > 0 ? `in ${hrs}h`   : `${hrs}h ago`
  return diff > 0 ? `in ${days}d` : `${days}d ago`
}

export function formatDurationMs(ms: number | null | undefined): string {
  if (!ms) return '—'
  if (ms < 1000)   return `${ms}ms`
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`
  return `${Math.floor(ms / 60_000)}m ${Math.round((ms % 60_000) / 1000)}s`
}

export function daemonRunStatusConfig(status: DaemonRunStatus): { label: string; bg: string; color: string; border: string } {
  switch (status) {
    case 'running':   return { label: '● Running',  bg: 'color-mix(in srgb, var(--accent) 12%, transparent)',  color: 'var(--accent)', border: 'color-mix(in srgb, var(--accent) 25%, transparent)' }
    case 'completed': return { label: '✓ Done',      bg: 'color-mix(in srgb, var(--ok) 10%, transparent)',   color: 'var(--ok)',     border: 'color-mix(in srgb, var(--ok) 25%, transparent)' }
    case 'failed':    return { label: '✕ Failed',    bg: 'color-mix(in srgb, var(--bad) 10%, transparent)',  color: 'var(--bad)',      border: 'color-mix(in srgb, var(--bad) 25%, transparent)' }
    case 'cancelled': return { label: '⊘ Cancelled', bg: 'color-mix(in srgb, var(--warn) 10%, transparent)', color: 'var(--warn)',       border: 'color-mix(in srgb, var(--warn) 25%, transparent)' }
    case 'aborted':   return { label: '⊘ Aborted',   bg: 'color-mix(in srgb, var(--warn) 10%, transparent)', color: 'var(--warn)',       border: 'color-mix(in srgb, var(--warn) 25%, transparent)' }
    default:          return { label: status,         bg: 'var(--surface-3)',   color: 'var(--text-3)',  border: 'var(--border)' }
  }
}
