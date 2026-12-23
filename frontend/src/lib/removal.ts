import type { RemovalResults } from '@/types/api'

// P-29 — words for removing finished child chats, shared by the removal dialog, its record and the delete dialog.

export const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

/** What a results list says, in one line ("Removed 2 chats and 1 set-up item"); null when the removal failed. */
export function removalSummary(r: RemovalResults | null | undefined): string | null {
  if (!r || r.error) return null
  const chats = (r.chats ?? []).filter(c => c.outcome === 'trashed' || c.outcome === 'deleted').length
  const setUp = (r.set_up ?? []).filter(s => s.outcome === 'deleted' || s.outcome === 'restored').length
  const parts = [chats ? plural(chats, 'chat') : null, setUp ? plural(setUp, 'set-up item') : null].filter(Boolean)
  return parts.length ? `Removed ${parts.join(' and ')}` : 'Nothing was removed'
}
