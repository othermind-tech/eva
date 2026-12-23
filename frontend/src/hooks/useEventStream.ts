import { useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { openEventStream, type EventFeed } from '@/api/events'
import { startNotice } from '@/lib/daemonStarts'
import { seedSuggestion } from '@/lib/taskSuggestions'
import { handleChatMessage } from '@/lib/chatMessageEvents'
import { useOpenChat } from '@/hooks/useChatApprovalAlerts'
import { useNotificationStore } from '@/store/notificationStore'
import { useChatStore } from '@/store/chatStore'
import { useDaemonWaits } from '@/store/daemonWaitStore'
import { useAlerts } from '@/ui'
import type { Conversation } from '@/types/api'
import { PackageX } from 'lucide-react'

export function useEventStream(): void {
  const push        = useNotificationStore((s) => s.push)
  const queryClient = useQueryClient()
  const esRef       = useRef<EventFeed | null>(null)
  const openChat    = useOpenChat()
  const openChatRef = useRef(openChat)
  useEffect(() => { openChatRef.current = openChat })

  useEffect(() => {
    let cancelled  = false
    let retryTimer: ReturnType<typeof setTimeout> | null = null

    const catchUp = () => {
      if (cancelled) return
      void queryClient.invalidateQueries({ queryKey: ['executions-running'] })
      void queryClient.invalidateQueries({ queryKey: ['daemons'] })
      void queryClient.invalidateQueries({ queryKey: ['daemon'] })
      void queryClient.invalidateQueries({ queryKey: ['daemon-executions'] })
      void queryClient.invalidateQueries({ queryKey: ['daemon-run-last'] })
    }

    async function connect() {
      if (cancelled) return

      // Close any stale connection before opening a fresh one with a new token
      if (esRef.current) {
        esRef.current.close()
        esRef.current = null
      }

      // Defined before openEventStream so the closure is ready when onerror fires
      const onError = () => {
        if (cancelled || retryTimer !== null) return
        // The feed was lost (closed, refused, or silent for too long): connect again with a fresh single-use token.
        retryTimer = setTimeout(() => { retryTimer = null; void connect() }, 3_000)
      }

      try {
        const es = await openEventStream(
          (evt) => {
            if (evt.event === 'conversation.titled') {
              // the open project chat keeps its heading in the store, not in a query
              if (useChatStore.getState().projectConvId === evt.conversation_id) useChatStore.setState({ projectConvTitle: evt.title })
              // Optimistic in-place patch for the list cache
              queryClient.setQueryData<Conversation[]>(['conversations'], old =>
                old?.map(c =>
                  c.id === evt.conversation_id ? { ...c, title: evt.title } : c
                ) ?? old
              )
              // Always invalidate — recovers from race where the new conversation
              // wasn't in cache yet when the title event arrived (setQueryData no-ops silently)
              void queryClient.invalidateQueries({ queryKey: ['conversations'] })
              queryClient.setQueriesData<{ id: string; title?: string; created_at: string }[]>(
                { queryKey: ['project-conversations'] },
                old =>
                  old?.map(c =>
                    c.id === evt.conversation_id ? { ...c, title: evt.title } : c
                  ) ?? old
              )
              queryClient.setQueryData<Conversation>(
                ['conversation', evt.conversation_id],
                old => old ? { ...old, title: evt.title } : old,
              )
              // Same race as the list cache: if ChatHeader's query for this exact
              // conversation wasn't mounted/fetched yet when the event arrived, the
              // patch above no-ops. Invalidate so it's correct whenever it does mount.
              void queryClient.invalidateQueries({ queryKey: ['conversation', evt.conversation_id] })
              return
            }

            // Section 85 (P-19) — keep the Activity tab's queries fresh as these
            // arrive, in addition to (not instead of) the normal notification
            // push below. Invalidate rather than optimistic-patch: none of these
            // payloads carry the full row shape the Activity tab needs to render,
            // so a refetch is the only way to get an accurate one anyway.
            if (evt.event === 'execution.awaiting_wakeup') {
              // Both — the row moves from 'running' shape to 'paused' shape,
              // and the paused (wakeups) list is what actually gains a new
              // entry here. Missing this one left new paused rows invisible
              // until something else (e.g. reopening the drawer) refetched.
              void queryClient.invalidateQueries({ queryKey: ['wakeups'] })
              void queryClient.invalidateQueries({ queryKey: ['executions-running'] })
            }
            if (evt.event === 'wakeup.resolved') {
              void queryClient.invalidateQueries({ queryKey: ['wakeups'] })
              void queryClient.invalidateQueries({ queryKey: ['executions-running'] })
            }
            if (evt.event === 'execution.completed' || evt.event === 'execution.failed' || evt.event === 'execution.cancelled') {
              void queryClient.invalidateQueries({ queryKey: ['executions-running'] })
              // the end of a background delegation (it outlives its run): the Run panel's lists are out of date. It is shown there, not as a notification.
              if (evt.background) {
                void queryClient.invalidateQueries({ queryKey: ['delegations'] })
                void queryClient.invalidateQueries({ queryKey: ['delegations-active'] })
                return
              }
            }
            // Section 90 (V6.49 Phase 3) — background-process lifecycle. Same
            // refresh-only treatment as above: neither payload carries the
            // full row shape the Activity tab needs, so refetch rather than patch.
            if (evt.event === 'process.stopped' || evt.event === 'process.crashed') {
              void queryClient.invalidateQueries({ queryKey: ['executions-running'] })
            }

            // A daemon run started, ended or changed state: the run the monitor shows (and the run history) is out of date.
            if (evt.event.startsWith('daemon.') && 'daemon_name' in evt) {
              void queryClient.invalidateQueries({ queryKey: ['daemon-run-last', evt.daemon_name] })
              void queryClient.invalidateQueries({ queryKey: ['daemon-executions', evt.daemon_name] })
              void queryClient.invalidateQueries({ queryKey: ['daemon', evt.daemon_name] })
              void queryClient.invalidateQueries({ queryKey: ['daemons'] })
            }

            // A daemon run started (any kind, also the next one in line) or the line behind it changed: the views were refreshed above.
            // `updated` is never a notification; a start is one only when the user queued it or it was scheduled.
            if (evt.event === 'daemon.updated') return
            if (evt.event === 'daemon.triggered') {
              const start = startNotice(evt)
              if (start) push({ ...evt, start })
              return
            }

            // Q-15 — a run waits for the user's answer. Only daemon runs are handled here: a chat shows its own question in the
            // chat. The wait is recorded (the running list says which runs wait; this adds the tool, the token and the deadline)
            // and the list is refreshed so the alert, the Activity row and the daemon card appear at once.
            if (evt.event === 'execution.awaiting_approval') {
              // a chat shows its own question in the chat; a daemon and a background helper have no chat window to show it
              const helper = evt.execution_mode === 'subagent_background'
              if (evt.execution_mode !== 'daemon' && !helper) { void queryClient.invalidateQueries({ queryKey: ['executions-running'] }); return }
              if (!helper && evt.daemon_name) void queryClient.invalidateQueries({ queryKey: ['daemon-run-last', evt.daemon_name] })
              useDaemonWaits.getState().add({
                executionId: evt.execution_id, conversationId: evt.conversation_id, daemonName: evt.daemon_name, mode: evt.execution_mode,
                toolName: evt.tool_name, scope: evt.scope, token: evt.approval_token, expiresAt: evt.expires_at ?? null, note: evt.note ?? null,
              })
              void queryClient.invalidateQueries({ queryKey: ['executions-running'] })
              void queryClient.invalidateQueries({ queryKey: ['daemons'] })
              if (!helper) push(evt)     // the alert is enough for a helper: the notification list's rows open daemons
              return
            }
            // The wait is over (approved, rejected, timed out, or the run was cancelled while it waited): it only clears things
            // and is not a notification of its own.
            if (evt.event === 'execution.approval_resolved') {
              useDaemonWaits.getState().remove(evt.execution_id)
              if (evt.execution_mode === 'daemon' && evt.daemon_name) void queryClient.invalidateQueries({ queryKey: ['daemon-run-last', evt.daemon_name] })
              // The question may still be open on screen (the wait ran out, or the run was cancelled while it waited): it can no longer
              // be answered, so close it and say why. An answer the user gave through the card closes it itself.
              const chat = useChatStore.getState()
              if (chat.approval.status === 'tool' && chat.approval.event.approval_token === evt.approval_token) {
                chat.clearApproval()
                if (evt.decision === 'timed_out' || evt.decision === 'cancelled') {
                  const id = `approval-over:${evt.execution_id}`
                  useAlerts.getState().raise({
                    id, tone: 'warn', group: 'problem',
                    title: evt.decision === 'timed_out' ? 'That request ran out of time.' : 'That run was cancelled.',
                    text: evt.decision !== 'timed_out' ? 'It was cancelled while it waited for you.'
                      // a helper question that ran out of time only means that one call was not run
                      : evt.scope === 'delegation' ? 'The helper was not started. The run goes on.' : 'Nobody answered in time, so the run was cancelled.',
                  })
                  setTimeout(() => useAlerts.getState().resolve(id), 8_000)
                }
              }
              void queryClient.invalidateQueries({ queryKey: ['executions-running'] })
              void queryClient.invalidateQueries({ queryKey: ['daemons'] })
              return
            }
            // The other two pauses (a plan to approve, the step limit). The chat shows its own question and the waiting-chat
            // alert reads the running list, so these only say "read it again". None of the four is a notification.
            if (evt.event === 'execution.awaiting_plan_approval' || evt.event === 'execution.awaiting_step_extension') {
              void queryClient.invalidateQueries({ queryKey: ['executions-running'] })
              return
            }
            // Over. If the question is still on screen (it ran out of time, or the run was stopped from somewhere else) it can no
            // longer be answered: close it, and say why when nobody answered.
            // A task card was offered, or settled (maybe in another window; a rewind withdraws it, undoing the rewind reopens it): the event
            // carries the card in its new state. Not a notification.
            if (evt.event === 'task.suggested' || evt.event === 'task.suggestion_resolved') { seedSuggestion(queryClient, evt.suggestion); return }

            // UX-03: a chat waits for the user's answer to a question, or the wait is over. The card is in the chat; this refreshes the
            // running list (the waiting-chat alert), and closes a card that was answered, skipped or timed out somewhere else.
            if (evt.event === 'execution.awaiting_input') { void queryClient.invalidateQueries({ queryKey: ['executions-running'] }); return }
            if (evt.event === 'execution.input_resolved') {
              useChatStore.getState().resolveQuestion(evt.question_token, evt.outcome)
              void queryClient.invalidateQueries({ queryKey: ['executions-running'] })
              return
            }
            // P-29: a chat asks to remove its finished child chats (the dialog comes with the chat's stream; this refreshes the waiting-chat
            // alert), the wait is over (closes a dialog answered in another window), and the chats that went (every window drops them).
            if (evt.event === 'execution.awaiting_removal') { void queryClient.invalidateQueries({ queryKey: ['executions-running'] }); return }
            if (evt.event === 'execution.removal_resolved') {
              useChatStore.getState().resolveRemoval(evt.removal_token, evt.outcome)
              void queryClient.invalidateQueries({ queryKey: ['executions-running'] })
              return
            }
            // ORG-01: an update brought one of EVA's defaults whose name the user already uses: theirs is kept, EVA's is not installed
            if (evt.event === 'defaults.clash') {
              void queryClient.invalidateQueries({ queryKey: ['defaults'] })
              const names = evt.items.map(i => `${i.kind}:${i.name}`).sort().join(',')
              useAlerts.getState().raise({
                id: `defaults-clash:${names}`, tone: 'warn', icon: PackageX, group: 'problem',
                title: evt.items.length === 1 ? 'One of EVA’s defaults is not installed.' : 'Some of EVA’s defaults are not installed.',
                text: evt.summary || 'You have your own item with that name. Rename yours to get EVA’s.',
              })
              return
            }
            // P-30: a message between a parent chat and a child (woke a chat, taken in by the run on screen, or held)
            if (evt.event === 'chat.message') { handleChatMessage(evt, queryClient, id => openChatRef.current(id)); return }
            if (evt.event === 'conversations.removed') {
              const gone = new Set(evt.conversation_ids)
              void queryClient.invalidateQueries({ queryKey: ['conversations'] })
              void queryClient.invalidateQueries({ queryKey: ['project-conversations'] })
              void queryClient.invalidateQueries({ queryKey: ['task-suggestions'] })
              for (const id of gone) queryClient.removeQueries({ queryKey: ['conversation', id] })
              const chat = useChatStore.getState()
              if (chat.activeConversationId && gone.has(chat.activeConversationId)) chat.startNewConversation()
              return
            }
            if (evt.event === 'execution.plan_approval_resolved' || evt.event === 'execution.step_extension_resolved') {
              const chat = useChatStore.getState()
              const plan = evt.event === 'execution.plan_approval_resolved'
              const open = evt.event === 'execution.plan_approval_resolved'
                ? chat.approval.status === 'plan' && chat.approval.event.plan_approval_token === evt.plan_approval_token
                : chat.stepLimitGate.status === 'active' && chat.stepLimitGate.event.step_extension_token === evt.step_extension_token
              if (open) {
                if (plan) chat.clearApproval()
                else chat.clearStepLimitGate()
                if (evt.decision === 'timed_out') {
                  const id = `approval-over:${evt.execution_id}`
                  useAlerts.getState().raise({
                    id, tone: 'warn', group: 'problem', title: 'That request ran out of time.',
                    text: plan ? 'Nobody answered the plan in time, so the run was cancelled.' : 'Nobody answered in time, so no more steps were allowed.',
                  })
                  setTimeout(() => useAlerts.getState().resolve(id), 8_000)
                }
              }
              void queryClient.invalidateQueries({ queryKey: ['executions-running'] })
              return
            }
            // P-21: the daily purge of the cleaner's trash: the trash list and the storage numbers change.
            if (evt.event === 'cleanup.trash_purge_started' || evt.event === 'cleanup.trash_purge_finished') {
              void queryClient.invalidateQueries({ queryKey: ['cleanup-trash'] })
              if (evt.event === 'cleanup.trash_purge_finished') void queryClient.invalidateQueries({ queryKey: ['storage-account'] })
            }
            // A cancelled daemon run (rejected tool, no answer in time, or cancelled by the user) is neither completed nor failed.
            if (evt.event === 'daemon.cancelled') {
              void queryClient.invalidateQueries({ queryKey: ['daemons'] })
              void queryClient.invalidateQueries({ queryKey: ['daemon-executions', evt.daemon_name] })
              void queryClient.invalidateQueries({ queryKey: ['executions-running'] })
            }

            // Section 102 - the session's primary was unusable at run time and a fallback
            // is answering. Remember it for the live turn (ExecutionStatusBar matches on
            // execution id), and still push it to the drawer below.
            if (evt.event === 'provider.fallback_promoted') {
              useChatStore.getState().setProviderPromotion({ executionId: evt.execution_id, summary: evt.summary })
            }

            push(evt)
          },
          onError,
          // the server answers the feed only with its first heartbeat (up to 30 s after connecting), so this second read comes late; it closes the
          // small gap between the first read below and the moment the feed is really listening
          catchUp,
        )
        if (cancelled) { es.close(); return }
        esRef.current = es
        // the feed is not replayed: a pause (or a daemon start) that happened while nothing listened is found by reading once, at once (also
        // after every reconnect)
        catchUp()
      } catch {
        // Token fetch failed — retry after a longer delay
        if (!cancelled && retryTimer === null) {
          retryTimer = setTimeout(() => { retryTimer = null; void connect() }, 5_000)
        }
      }
    }

    void connect()

    return () => {
      cancelled = true
      if (retryTimer) { clearTimeout(retryTimer); retryTimer = null }
      if (esRef.current) { esRef.current.close(); esRef.current = null }
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []) // push and queryClient are stable Zustand/TanStack refs
}
