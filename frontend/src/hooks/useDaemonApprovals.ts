import { useCallback, useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ShieldQuestion } from 'lucide-react'
import { executionsApi } from '@/api/executions'
import { readPendingApproval } from '@/lib/daemonApproval'
import { useChatStore } from '@/store/chatStore'
import { useDaemonWaits, type DaemonWait } from '@/store/daemonWaitStore'
import { useAlerts } from '@/ui'
import type { RunningExecutionSummary, SSEApprovalRequired } from '@/types/api'

// A daemon run that needs the user's answer (Q-15). The daemon has no chat window, so nothing would tell the user: the run sits
// there until its wait runs out and is then cancelled. Three things make it visible:
//   - an alert ("<daemon> is waiting for your approval") with a Review button, for as long as the run waits;
//   - the Activity tab row and the daemon's card say so, with the same button;
//   - Review reads the question from the daemon's stream and opens the usual approval card.
// Who waits is decided by the running list (`status: "awaiting_approval"`); the events only make it arrive at once.

export interface ReviewTarget { executionId: string; conversationId: string; token?: string; fallback?: SSEApprovalRequired }

/** Whether a row of the running list is a daemon run that waits for the user. */
export const isWaitingDaemon = (r: RunningExecutionSummary): boolean => r.execution_mode === 'daemon' && r.status === 'awaiting_approval'

/**
 * Whether a row of the running list is a question nothing else would show: a daemon run, or a background helper (its chat run may be over, so no chat
 * stream carries the card). Both get an alert with a Review button.
 */
export const needsAlert = (r: RunningExecutionSummary): boolean => r.status === 'awaiting_approval' && (r.execution_mode === 'daemon' || r.execution_mode === 'subagent_background')

/** What is known about the question a run waits on. The running list's row has it (also after a restart); the event adds nothing the row lacks except the reasons. */
export interface WaitDetails { toolName: string | null; token: string | undefined; expiresAt: number | null }
export const waitDetails = (row: RunningExecutionSummary, event?: DaemonWait): WaitDetails => ({
  toolName: row.tool_name ?? event?.toolName ?? null,
  token: row.approval_token ?? event?.token,
  expiresAt: row.expires_at ?? event?.expiresAt ?? null,
})

/** The details of the question a (waiting) run asks, from its row and, failing that, from the event. */
export function useWaitDetails(row: RunningExecutionSummary | undefined): WaitDetails | null {
  const event = useDaemonWaits(s => (row ? s.waits[row.execution_id] : undefined))
  return row ? waitDetails(row, event) : null
}

const timeOf = (epochSeconds: number) => new Date(epochSeconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

/** Opens the approval card for a daemon run that waits. Used by the alert, the Activity row, the daemon card and the notification. */
export function useReviewApproval() {
  const raise = useAlerts(s => s.raise)
  const resolve = useAlerts(s => s.resolve)
  const queryClient = useQueryClient()
  const [busy, setBusy] = useState<string | null>(null)

  const say = useCallback((id: string, title: string, text?: string) => {
    raise({ id, tone: 'warn', title, text, group: 'problem' })
    setTimeout(() => resolve(id), 8_000)   // a note, not something to decide: it goes by itself
  }, [raise, resolve])

  const review = useCallback(async (t: ReviewTarget) => {
    if (useChatStore.getState().approval.status !== 'idle') {
      say('approval-open', 'Answer the open question first.', 'Another request is waiting for you on screen.')
      return
    }
    setBusy(t.executionId)
    try {
      // a background helper's question may not be on any stream: the running list's own details make the card then
      const event = (await readPendingApproval(t.conversationId, { token: t.token }).catch(e => { if (t.fallback) return null; throw e })) ?? t.fallback ?? null
      if (!event) {
        say('approval-gone', 'That request is no longer waiting.', 'It was answered, or the wait ran out.')
        void queryClient.invalidateQueries({ queryKey: ['executions-running'] })
        return
      }
      useChatStore.getState().setApproval({ status: 'tool', event })
    } catch {
      say('approval-failed', 'Could not load the request.', 'Check the connection and try again.')
    } finally {
      setBusy(null)
    }
  }, [say, queryClient])

  return { review, busy }
}

/** The run of this daemon that waits for the user's answer, if there is one (the running list is shared and kept fresh by the events). */
export function useWaitingDaemon(name: string): RunningExecutionSummary | undefined {
  const { data = [] } = useQuery({ queryKey: ['executions-running'], queryFn: executionsApi.listRunning, staleTime: 10_000 })
  return data.find(r => isWaitingDaemon(r) && r.daemon_name === name)
}

/** How a background helper is named wherever it asks or runs. Its name may be missing (an older backend). */
export const helperLabel = (name: string | null | undefined): string => (name ? `The background helper "${name}"` : 'The background helper')

/**
 * Who asks, for the approval card: a daemon, a background helper, or EVA (a chat or plan run). `execution_mode` decides: a helper has
 * a `daemon_name` too (its agent's name), so a name never says that a run is a daemon.
 */
export function useAskerOfRun(executionId: string): string {
  const w = useDaemonWaits(s => s.waits[executionId])
  const { data = [] } = useQuery({ queryKey: ['executions-running'], queryFn: executionsApi.listRunning, staleTime: 10_000 })
  const row = data.find(r => r.execution_id === executionId)
  const mode = row?.execution_mode ?? w?.mode
  const name = row?.daemon_name ?? w?.daemonName
  if (mode === 'subagent_background') return helperLabel(name)
  if (mode === 'daemon' && name) return `The daemon "${name}"`
  return 'EVA'
}

/**
 * The card for a background helper's question when no stream has it any more: built from the running list's own details (so it has no
 * call arguments). Undefined for any other run, and without a token there is nothing to answer.
 */
export function helperFallback(r: RunningExecutionSummary, w: WaitDetails, known?: DaemonWait): SSEApprovalRequired | undefined {
  if (r.execution_mode !== 'subagent_background' || !w.token) return undefined
  return {
    type: 'approval_required', timestamp: 0, execution_id: r.execution_id, approval_token: w.token, tool_name: w.toolName ?? 'a tool',
    authority: 'mutating', scope: (r.scope ?? known?.scope ?? 'tool') as SSEApprovalRequired['scope'], note: known?.note ?? null,
    purpose: r.purpose ?? null,
  } as unknown as SSEApprovalRequired
}

/** Raises one alert per daemon run that waits and removes it when the wait is over. Mount once in the app frame. */
export function useDaemonApprovalAlerts() {
  const raise = useAlerts(s => s.raise)
  const resolve = useAlerts(s => s.resolve)
  const waits = useDaemonWaits(s => s.waits)
  const { review } = useReviewApproval()
  const raised = useRef<Set<string>>(new Set())

  const { data: running = [] } = useQuery({
    queryKey: ['executions-running'],
    queryFn: executionsApi.listRunning,
    // The events refresh it at once; the poll is the safety net while something waits (an event lost during a reconnect).
    refetchInterval: q => ((q.state.data ?? []).some(needsAlert) ? 30_000 : false),
  })

  useEffect(() => {
    const now = new Set<string>()
    for (const r of running.filter(needsAlert)) {
      const id = `approval:${r.execution_id}`
      now.add(id)
      const w = waitDetails(r, waits[r.execution_id])
      const helper = r.execution_mode === 'subagent_background'
      const known = waits[r.execution_id]
      const name = helper ? helperLabel(r.daemon_name ?? known?.daemonName) : (r.daemon_name ?? known?.daemonName ?? 'A daemon')
      const scope = (r.scope ?? known?.scope ?? 'tool') as SSEApprovalRequired['scope']
      // for a helper question, no answer means only that this one call is not run
      const until = !w.expiresAt ? '' : scope === 'delegation' ? ` Nothing is started if nobody answers by ${timeOf(w.expiresAt)}.` : ` It is cancelled if nobody answers by ${timeOf(w.expiresAt)}.`
      const fallback = helperFallback(r, w, known)
      raise({
        id, tone: 'warn', icon: ShieldQuestion, group: 'decision', desktop: true,
        title: `${name} is waiting for your approval.`,
        text: w.toolName ? `It wants to use ${w.toolName}.${until}` : 'It needs your answer before it can go on.',
        actions: [{ label: 'Review', primary: true, onClick: () => { void review({ executionId: r.execution_id, conversationId: r.conversation_id, token: w.token, fallback }) } }],
      })
    }
    // Waits that ended (answered, timed out, cancelled) leave the Alerts tab.
    for (const id of raised.current) if (!now.has(id)) resolve(id)
    raised.current = now
  }, [running, waits, raise, resolve, review])
}
