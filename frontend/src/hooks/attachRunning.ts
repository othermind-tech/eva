import { executionsApi } from '@/api/executions'
import { serverTime } from '@/lib/serverTime'
import { useChatStore } from '@/store/chatStore'
import type { RunningExecutionSummary } from '@/types/api'

// A chat opened while its run is still going (after a reload, or after switching away and back) is re-attached to it. The server's
// stream replays the run from its first event, so the half-written rows of that turn are dropped and the turn is rebuilt from the replay.
// Call it after the chat's messages have been loaded.

const CHAT_MODES = new Set(['conversational', 'plan_execute'])

/** The running list's row for a chat run of this conversation, if one is live. */
const liveRow = (rows: RunningExecutionSummary[], conversationId: string) =>
  rows.find(r => r.conversation_id === conversationId && CHAT_MODES.has(r.execution_mode) && r.status !== 'awaiting_wakeup')

export async function attachIfRunning(conversationId: string): Promise<void> {
  let rows: RunningExecutionSummary[]
  try { rows = await executionsApi.listRunning() } catch { return }      // the chat shows what the record has
  const row = liveRow(rows, conversationId)
  if (!row) return
  const s = useChatStore.getState()
  if (s.activeConversationId !== conversationId || s.activeExecutionId) return    // the user moved on, or a new run started meanwhile
  s.reattach(row.execution_id, row.started_at ? serverTime(row.started_at).getTime() : null)
}

export type GateKind = 'awaiting_approval' | 'awaiting_plan_approval' | 'awaiting_step_extension'

/**
 * A replayed stream also repeats the questions that were already answered. For a re-attached run a question is shown only when the
 * server says the run is waiting on exactly that one now. (A run that was not re-attached shows every question, as before.)
 */
export async function gateStillOpen(executionId: string, kind: GateKind, token?: string | null): Promise<boolean> {
  if (useChatStore.getState().attachedExecutionId !== executionId) return true
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      const row = (await executionsApi.listRunning()).find(r => r.execution_id === executionId)
      if (row?.status === kind && (!token || !row.approval_token || row.approval_token === token)) return true
    } catch { /* try once more */ }
    if (attempt === 0) await new Promise(r => setTimeout(r, 800))
  }
  return false
}
