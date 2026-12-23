import { extractErrorDetail, isUnreachableError } from '@/lib/errors'
import { formatBytes } from '@/lib/utils'
import type { CleanupAction, CleanupRow, CleanupSafety } from '@/types/api'

export const offline = "Couldn't reach the server. Check your connection and try again."
export const errText = (e: unknown, fallback: string) => (isUnreachableError(e) ? offline : extractErrorDetail(e, fallback))

/** "at least 1.2 GB" when the measurement ran out of budget (the number is a lower bound). */
export const sizeText = (bytes: number, truncated?: boolean) => `${truncated ? 'at least ' : ''}${formatBytes(bytes)}`

export const SAFETY: Record<CleanupSafety, { label: string; tone: 'ok' | 'warn' | 'accent'; hint: string }> = {
  safe:        { label: 'Safe',        tone: 'ok',     hint: 'Nothing of yours is in it.' },
  check_first: { label: 'Check first', tone: 'warn',   hint: 'Look at what is in it before you remove it.' },
  review:      { label: 'Review',      tone: 'accent', hint: 'It may hold something you still want.' },
}

export const CATEGORY_TITLES: Record<string, string> = {
  orphans: 'Leftovers', conversations: 'Chats', scratch: 'Working files', restore_points: 'Restore points', database: 'Database', caches: 'Caches',
}

/** What happens to a row, in words. `mixed` says how much goes each way. */
export function actionText(row: Pick<CleanupRow, 'action' | 'trash_bytes' | 'delete_bytes' | 'recoverable_for_days'>): string {
  const days = row.recoverable_for_days ?? 7
  switch (row.action as CleanupAction) {
    case 'trash':   return `Moved to the trash, recoverable for ${days} days`
    case 'delete':  return 'Deleted immediately, cannot be undone'
    case 'mixed':   return `${formatBytes(row.trash_bytes)} moved to the trash (recoverable for ${days} days), ${formatBytes(row.delete_bytes)} deleted immediately`
    case 'compact': return 'Gives back the empty space inside EVA’s database; nothing is deleted'
  }
}

/** A word for the age of a time stamp ("3 days ago"); the server's times may have no zone. */
export function ageText(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return ''
  const t = Date.parse(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + 'Z')
  if (Number.isNaN(t)) return ''
  const days = Math.floor((now - t) / 86_400_000)
  if (days < 1) return 'today'
  if (days < 60) return `${days} ${days === 1 ? 'day' : 'days'} ago`
  const months = Math.floor(days / 30)
  return months < 24 ? `${months} months ago` : `${Math.floor(months / 12)} years ago`
}
