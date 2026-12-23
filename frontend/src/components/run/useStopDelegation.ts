import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { delegationsApi } from '@/api/delegations'
import { errText } from '@/components/storage/format'
import { useChatStore } from '@/store/chatStore'
import type { DelegationRow } from './useRunDelegations'

/**
 * Stop one delegation on its own (`POST /conversations/{id}/delegations/{lane_id}/cancel`). The answer is "cancelling": the delegation ends at its next
 * check, and the parent run goes on with a cancelled result, so the row says "stopping…" until the lists show it ended. A 409 means it had already ended.
 */
export function useStopDelegation(): { stop: (r: DelegationRow, reason?: string) => void; stopping: (r: DelegationRow) => boolean; error: string | null } {
  const qc = useQueryClient()
  const conversationId = useChatStore(s => s.activeConversationId)
  const [pending, setPending] = useState<Set<string>>(new Set())
  const [error, setError] = useState<string | null>(null)

  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ['delegations'] })
    void qc.invalidateQueries({ queryKey: ['delegations-active'] })
  }

  const stop = (r: DelegationRow, reason?: string) => {
    if (!conversationId || !r.laneId) return
    setError(null)
    setPending(p => new Set(p).add(r.key))
    delegationsApi.cancel(conversationId, r.laneId, reason || undefined)
      .then(() => {
        if (reason) useChatStore.getState().noteStopReason(r.key, reason)
        refresh()
      })
      .catch(e => {
        const status = (e as { status?: number }).status
        setPending(p => { const n = new Set(p); n.delete(r.key); return n })
        setError(status === 409 ? `${r.agentName} had already ended.` : errText(e, `Could not stop ${r.agentName}.`))
        refresh()
      })
  }
  return { stop, stopping: r => pending.has(r.key) && r.status === 'running', error }
}
