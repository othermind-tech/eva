import { useEffect, useRef, useCallback } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { seedSuggestion } from '@/lib/taskSuggestions'
import { SSE_ENDPOINT, SSE_TIMEOUT_MS } from '@/lib/constants'
import { apiMessagesToUI, useChatStore } from '@/store/chatStore'
import { authApi } from '@/api/auth'
import { useAuthStore } from '@/store/authStore'
import { laneKey } from '@/lib/delegation'
import { peerMessageOf } from '@/lib/peerMessage'
import { gateStillOpen } from './attachRunning'
import { conversationsApi } from '@/api/conversations'
import { executionsApi } from '@/api/executions'
import type { SSEMessageReceived, SSERemovalRequired, SSERemovalResolved,
  SSEEvent, SSEText, SSEReasoning, SSEToolCall,
  SSEToolResult, SSEApprovalRequired, SSEPlanApprovalRequired,
  SSEUsage, SSEStatus, SSEError, SSESubagent, SSEStepProgress,
  SSEProviderFallback, SSEStepLimitReached, SSECancelled, SSETasks, SSEQuestionRequired, SSEQuestionResolved, SSETaskSuggested,
} from '@/types/api'

// The waits between attempts to get a lost stream back (about a minute and a half in all).
const RETRY_WAITS = [1_000, 2_000, 4_000, 8_000, 15_000, 30_000, 30_000]

/**
 * useSSE — fetch-based SSE reader (replaces native EventSource).
 *
 * Using fetch instead of EventSource gives us:
 *   - Actual HTTP status codes when the request fails
 *   - Authorization header support (Bearer token)
 *   - Reliable streaming through the Vite dev proxy
 *
 * Flow:
 *   1. POST /auth/sse-token → single-use UUID (30s TTL)
 *   2. fetch GET /eva_response?conversation_id=...&sse_token=...
 *   3. Stream body lines → parse SSE → dispatch events
 *
 * Only opens when BOTH conversationId AND executionId are set.
 */
export function useSSE(conversationId: string | null, executionId: string | null) {
  const queryClient       = useQueryClient()
  const abortRef         = useRef<AbortController | null>(null)
  const timeoutRef       = useRef<ReturnType<typeof setTimeout> | null>(null)
  const msgIdRef         = useRef<string | null>(null)
  const connectedExecRef = useRef<string | null>(null)
  const genRef           = useRef(0)     // one per connection: a connection for a chat that was left never writes into the screen
  const startedRef       = useRef<string | null>(null)
  const timedOutRef      = useRef(false)
  const failuresRef      = useRef(0)     // connections lost in a row without the stream starting
  const connectRef       = useRef<(convId: string) => Promise<void>>(async () => {})

  const {
    startAssistantMessage, appendTextChunk, appendReasoningChunk,
    addToolCall, resolveToolCall, finalizeMessage, attachUsage,
    setStreaming, setWorkerDown, setApproval, setActiveExecution,
    addStreamError, appendErrorBlock, setStepProgress, applyStepProgress, setStatusMessage, setProviderFallbackNotice,
    startSubagentDelegation, appendSubagentEvent, finalizeSubagentDelegation, closeOpenSubagents,
    applyTasks, closeOpenTasks, closePlan, closeQuestions, addQuestion, resolveQuestion, addSuggestion, addRemoval, resolveRemoval,
    setStepLimitGate,
  } = useChatStore()

  const resetTimeout = useCallback(() => {
    if (timeoutRef.current) clearTimeout(timeoutRef.current)
    timeoutRef.current = setTimeout(() => {
      if (import.meta.env.DEV) console.warn('[useSSE] timeout — no ping received, aborting')
      setWorkerDown(true)
      timedOutRef.current = true
      abortRef.current?.abort()
    }, SSE_TIMEOUT_MS)
  }, [setWorkerDown])

  /**
   * The stream was lost while its chat is on screen (not because we left it). While the run is still going, follow it again from the start
   * (the turn is dropped first, so nothing shows twice); if it ended meanwhile, show what the record kept.
   */
  const recover = useCallback(async (convId: string, gen: number) => {
    const execId = connectedExecRef.current
    const stale = () => gen !== genRef.current
    if (!execId || stale()) return
    const giveUp = () => {
      setStatusMessage(null)
      setStreaming(false)
      addStreamError('The connection was lost. Reopen this chat to see where the run is.', 'unknown')
    }
    if (++failuresRef.current > RETRY_WAITS.length) { giveUp(); return }
    setStreaming(true)
    setStatusMessage('Connection lost. Reconnecting…')
    for (const wait of RETRY_WAITS) {
      await new Promise(r => setTimeout(r, wait))
      if (stale()) return
      try {
        const live = (await executionsApi.listRunning()).some(r => r.execution_id === execId)
        if (stale()) return
        if (live) {
          useChatStore.getState().reattach(execId, useChatStore.getState().executionStartedAt)
          setStatusMessage(null)
          void connectRef.current(convId)
          return
        }
        const { messages, has_more, next_cursor } = await conversationsApi.getMessages(convId, { limit: 100 })
        if (stale()) return
        useChatStore.getState().loadMessages(apiMessagesToUI(messages), has_more, next_cursor)
        setStatusMessage(null)
        setStreaming(false)
        return
      } catch { /* the server is not answering yet */ }
    }
    giveUp()
  }, [setStreaming, setStatusMessage, addStreamError])

  const connect = useCallback(async (convId: string) => {
    const gen = ++genRef.current
    const stale = () => gen !== genRef.current
    msgIdRef.current = null
    timedOutRef.current = false
    let sawDone = false
    let recovering = false
    const lost = () => { if (!stale() && !sawDone) { recovering = true; void recover(convId, gen) } }
    // Step 1 — fetch a single-use SSE token (valid for 30s)
    let sseToken: string
    try {
      const { sse_token } = await authApi.getSseToken()
      sseToken = sse_token
    } catch (err) {
      if (import.meta.env.DEV) console.error('[useSSE] failed to get SSE token', err)
      setWorkerDown(true)
      lost()
      return
    }
    if (stale()) return

    // Step 2 — open a fetch stream with the sse_token
    const url = `${SSE_ENDPOINT(convId)}&sse_token=${encodeURIComponent(sseToken)}`
    if (import.meta.env.DEV) console.debug('[useSSE] connecting (fetch) →', url)

    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller

    let response: Response
    try {
      const accessToken = useAuthStore.getState().token
      response = await fetch(url, {
        signal: controller.signal,
        headers: {
          'Accept': 'text/event-stream',
          'Cache-Control': 'no-cache',
          ...(accessToken ? { 'Authorization': `Bearer ${accessToken}` } : {}),
        },
      })
    } catch (err: unknown) {
      if (err instanceof Error && err.name === 'AbortError') return
      if (import.meta.env.DEV) console.error('[useSSE] fetch connection failed', err)
      setWorkerDown(true)
      lost()
      return
    }

    if (stale()) { controller.abort(); return }

    if (!response.ok) {
      const body = await response.text().catch(() => '(no body)')
      if (import.meta.env.DEV) console.error(`[useSSE] HTTP ${response.status} from SSE endpoint:`, body)
      setWorkerDown(response.status >= 500)
      lost()
      return
    }

    if (!response.body) {
      if (import.meta.env.DEV) console.error('[useSSE] response has no body')
      lost()
      return
    }

    resetTimeout()
    if (import.meta.env.DEV) console.debug('[useSSE] stream open, reading…')

    // ── Event dispatcher ────────────────────────────────────────────────────
    const dispatch = (raw: string, eventType: string) => {
      if (stale()) return
      resetTimeout()
      let evt: SSEEvent
      try { evt = JSON.parse(raw) } catch { return }

      // Prefer the event type from the SSE "event:" line if the JSON doesn't have a type
      const type = evt.type ?? eventType

      switch (type) {
        case 'init':
          failuresRef.current = 0
          msgIdRef.current = startAssistantMessage()
          setWorkerDown(false)
          if (import.meta.env.DEV) console.debug('[useSSE] init → msgId', msgIdRef.current)
          break

        case 'status': {
          // Transient status message (e.g. "Summarising conversation…")
          // Arrives before the first text chunk; cleared when text starts flowing.
          const e = evt as SSEStatus
          setStatusMessage(e.message)
          break
        }

        case 'provider_fallback': {
          const e = evt as SSEProviderFallback
          setProviderFallbackNotice({ provider: e.provider, model: e.model })
          break
        }

        case 'text': {
          const e = evt as SSEText
          // Clear any status message once real content starts arriving
          setStatusMessage(null)
          if (msgIdRef.current) appendTextChunk(msgIdRef.current, e.content)
          break
        }

        case 'reasoning': {
          const e = evt as SSEReasoning
          if (msgIdRef.current) appendReasoningChunk(msgIdRef.current, e.content)
          break
        }

        case 'tool_call': {
          const raw = evt as unknown as Record<string, unknown>
          // Backend uses call_id / arguments; spec uses tool_call_id / tool_input
          const normalised: SSEToolCall = {
            type:         'tool_call',
            timestamp:    (raw.timestamp as number) ?? Date.now(),
            tool_name:    raw.tool_name as string,
            tool_call_id: (raw.tool_call_id ?? raw.call_id) as string,
            tool_input:   (raw.tool_input ?? raw.arguments ?? {}) as Record<string, unknown>,
          }
          if (msgIdRef.current) addToolCall(msgIdRef.current, normalised)
          break
        }

        case 'tool_result': {
          const raw = evt as unknown as Record<string, unknown>
          // Backend uses call_id; spec uses tool_call_id — normalise to match stored blocks
          const normalised: SSEToolResult = {
            type:         'tool_result',
            timestamp:    (raw.timestamp as number) ?? Date.now(),
            tool_name:    raw.tool_name as string,
            tool_call_id: (raw.tool_call_id ?? raw.call_id) as string,
            result:       raw.result,
            // A live frame has no is_error (the record does): a refused or failed call says `ok: false` in its result.
            is_error:     (raw.is_error as boolean | undefined) ?? (raw.result as { ok?: unknown } | null | undefined)?.ok === false,
          }
          if (import.meta.env.DEV) console.debug('[useSSE] tool_result → resolving', normalised.tool_call_id, 'msgId', msgIdRef.current)
          if (msgIdRef.current) resolveToolCall(msgIdRef.current, normalised)
          break
        }

        case 'approval_required': {
          const e = evt as SSEApprovalRequired
          setActiveExecution(e.execution_id)
          void gateStillOpen(e.execution_id, 'awaiting_approval', e.approval_token).then(open => { if (open && !stale()) setApproval({ status: 'tool', event: e, inline: true }) })
          break
        }

        case 'plan_approval_required': {
          const e = evt as SSEPlanApprovalRequired
          setActiveExecution(e.execution_id)
          void gateStillOpen(e.execution_id, 'awaiting_plan_approval').then(open => { if (open && !stale()) setApproval({ status: 'plan', event: e, plan: e.plan }) })
          break
        }

        case 'question_required': {
          // UX-03: the run waits for the user's answer to the model's question. A replayed stream repeats questions already answered:
          // the block is found by its token and keeps its outcome (the `question_resolved` after it says it again).
          const e = evt as SSEQuestionRequired
          setActiveExecution(e.execution_id)
          if (msgIdRef.current) addQuestion(msgIdRef.current, { kind: 'question', token: e.question_token, executionId: e.execution_id, questions: e.questions, status: 'waiting', expiresAt: e.expires_at ?? null })
          break
        }

        case 'removal_required': {
          // P-29: the model asks to remove child chats. The run waits; the dialog shows the open request, the block stays as its record.
          const e = evt as SSERemovalRequired
          setActiveExecution(e.execution_id)
          if (msgIdRef.current) addRemoval(msgIdRef.current, { kind: 'removal', token: e.removal_token, executionId: e.execution_id, plan: e.plan, status: 'waiting', expiresAt: e.expires_at ?? null })
          break
        }

        case 'message_received': {
          // P-30: a message from the parent, a child or a helper. The first frame of a run it woke (that turn already starts with it,
          // so it is not added twice), or one this run took in before its next model call: shown in the turn where it was read.
          const e = evt as SSEMessageReceived
          useChatStore.getState().addPeerMessages([{ kind: 'peer_message', id: e.message_id, ...peerMessageOf(e.content ?? '', e) }])
          break
        }

        case 'removal_resolved': {
          const e = evt as SSERemovalResolved
          resolveRemoval(e.removal_token, e.outcome, e.results)
          if (e.outcome === 'removed') {
            void queryClient.invalidateQueries({ queryKey: ['conversations'] })
            void queryClient.invalidateQueries({ queryKey: ['project-conversations'] })
            void queryClient.invalidateQueries({ queryKey: ['daemons'] })
          }
          break
        }

        case 'task_suggested': {
          // The model offers a task as a card. The run goes on: nothing waits. The card's state is the server's (open until the user clicks).
          const e = evt as SSETaskSuggested
          seedSuggestion(queryClient, e.suggestion)
          if (msgIdRef.current) addSuggestion(msgIdRef.current, { kind: 'suggestion', suggestionId: e.suggestion.id, title: e.suggestion.title, description: e.suggestion.description })
          break
        }

        case 'question_resolved': {
          const e = evt as SSEQuestionResolved
          resolveQuestion(e.question_token, e.outcome, e.answers, e.skipped)
          break
        }

        case 'usage': {
          // Attach token counts to the message without stopping the stream.
          // The 'done' event is authoritative for stream termination.
          // Multiple usage events may arrive (running totals from OpenAI/Groq) —
          // last one wins, which is always the final count.
          const e = evt as SSEUsage
          if (msgIdRef.current) attachUsage(msgIdRef.current, e)
          break
        }

        case 'subagent': {
          const e = evt as SSESubagent
          if (msgIdRef.current) {
            // the stream's timestamps are epoch seconds; the store keeps milliseconds
            const ts = e.timestamp ? (e.timestamp < 1e12 ? e.timestamp * 1000 : e.timestamp) : Date.now()
            const key = laneKey(e.agent_name, e.parent_call_id)
            if (e.event === 'started') {
              startSubagentDelegation(msgIdRef.current, {
                agentName: e.agent_name, key, ts: e.started_at ? e.started_at * 1000 : ts, parentCallId: e.parent_call_id, parentDelegation: e.parent_delegation, depth: e.depth,
                provider: e.provider, model: e.model, description: e.description,
                laneId: e.lane_id ?? null, background: e.background, executionId: e.execution_id ?? null,
              })
            } else if (e.event === 'completed' || e.event === 'failed') {
              // A failed delegation sends `failed`, then a closing `completed` with success: false: the first one decides, and a
              // `completed` that says success: false is a failure too.
              // (a delegation the user stopped says status: "cancelled" on both frames)
              const status = e.status === 'cancelled' ? 'cancelled' : e.event === 'failed' || e.success === false ? 'failed' : 'completed'
              finalizeSubagentDelegation(msgIdRef.current, key, status, ts, { durationMs: e.duration_ms, tokens: e.tokens, provider: e.provider, model: e.model })
            } else {
              appendSubagentEvent(msgIdRef.current, key, {
                event:    e.event,
                content:  e.content,
                toolName: e.tool_name,
                ts,
              })
            }
          }
          break
        }

        case 'tasks': {
          // T-04: the whole checklist, every time: it replaces the list with the same key (also what a reconnect replays).
          const e = evt as SSETasks
          if (msgIdRef.current) {
            applyTasks(msgIdRef.current, {
              key: laneKey(e.agent, e.parent_call_id), agent: e.agent, parentCallId: e.parent_call_id ?? null,
              source: e.source, final: e.final, items: e.tasks ?? [],
            })
          }
          break
        }

        case 'cancelled': {
          // Emitted the moment the execution's broker status flips to 'cancelled' —
          // arrives just before 'finish'/'done' on the same connection. Without this,
          // a cancelled run that produced no (or only partial) text ends as a silent
          // blank bubble — this gives the user an explicit acknowledgment instead.
          // isStreaming is NOT touched here; 'done' remains the sole authority for that
          // (see the 'done' case below and MessageInput.tsx's stopRequested flow).
          const e = evt as SSECancelled
          if (import.meta.env.DEV) console.debug('[useSSE] cancelled event', e)
          if (connectedExecRef.current) closeQuestions(connectedExecRef.current)     // Stop works while a question waits
          if (msgIdRef.current) {
            closePlan(msgIdRef.current)
            appendTextChunk(msgIdRef.current, `\n\n_${e.message ? `Cancelled. ${e.message}` : e.reason === 'user' ? 'Cancelled by user.' : 'Cancelled.'}_`)
          }
          break
        }

        case 'finish': {
          // 'finish' signals the LLM stopped generating. Usage may or may not have
          // arrived yet. Do NOT stop the stream here — 'done' is authoritative.
          // Just ensure the message is finalised if 'done' never comes.
          if (msgIdRef.current) {
            const state = useChatStore.getState()
            const msg   = state.messages.find(m => m.id === msgIdRef.current)
            // If done never fires, finalise here as a safety net
            if (!msg?.usage) {
              // Give a short grace period for a trailing usage event
              setTimeout(() => {
                finalizeMessage(msgIdRef.current!)
              }, 500)
            }
          }
          break
        }

        case 'done':
          sawDone = true
          if (timeoutRef.current) clearTimeout(timeoutRef.current)
          if (connectedExecRef.current) closeQuestions(connectedExecRef.current)
          // Finalise the message — usage should already be attached via attachUsage
          if (msgIdRef.current) { closeOpenSubagents(msgIdRef.current, Date.now()); closeOpenTasks(msgIdRef.current); finalizeMessage(msgIdRef.current) }
          setStreaming(false)
          connectedExecRef.current = null
          controller.abort()
          break

        case 'error': {
          const e = evt as SSEError
          if (import.meta.env.DEV) console.warn('[useSSE] error event from server', e)
          // Per-step errors (e.g. a duplicate-tool-call guard) are often
          // recoverable — the backend may replan and keep streaming on this
          // same connection. Append the error inline into the message
          // currently in progress rather than ending the stream; 'done' is
          // the only authoritative end-of-execution signal (the SSE relay
          // always sends it once the execution's status is truly terminal —
          // see eva_response.py's terminal-state handling).
          if (msgIdRef.current) {
            appendErrorBlock(msgIdRef.current, e.message ?? 'An unknown error occurred.', e.error_type ?? 'unknown', e.provider)
          } else {
            addStreamError(
              e.message ?? 'An unknown error occurred.',
              e.error_type ?? 'unknown',
              e.provider,
            )
          }
          break
        }

        case 'step_progress': {
          const e = evt as SSEStepProgress
          setStepProgress({
            step_index:  e.step_index,
            total_steps: e.total_steps,
            step_title:  e.step_title,
            step_status: e.step_status,
          })
          if (msgIdRef.current) applyStepProgress(msgIdRef.current, e)
          break
        }

        case 'step_limit_reached': {
          const e = evt as SSEStepLimitReached
          setActiveExecution(e.execution_id)
          void gateStillOpen(e.execution_id, 'awaiting_step_extension').then(open => { if (open && !stale()) setStepLimitGate({ status: 'active', event: e }) })
          break
        }

        case 'ping':
          break

        default:
          if (import.meta.env.DEV) console.debug('[useSSE] unknown event type:', type, raw)
      }
    }

    // ── SSE line parser ──────────────────────────────────────────────────────
    const reader  = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer    = ''
    let eventType = 'message'
    let dataLines: string[] = []

    try {
      while (true) {
        const { done, value } = await reader.read()
        if (done) {
          if (import.meta.env.DEV) console.debug('[useSSE] stream ended (done)')
          // the body ended without a `done` event: the connection was lost (or the server failed mid-stream)
          lost()
          break
        }

        buffer += decoder.decode(value, { stream: true })

        // Process complete lines
        const lines = buffer.split('\n')
        buffer = lines.pop() ?? ''   // last incomplete line stays in buffer

        for (const line of lines) {
          if (line === '' || line === '\r') {
            // Blank line = dispatch accumulated event
            if (dataLines.length > 0) {
              dispatch(dataLines.join('\n'), eventType)
            }
            eventType = 'message'
            dataLines = []
          } else if (line.startsWith('event:')) {
            eventType = line.slice(6).trim()
          } else if (line.startsWith('data:')) {
            dataLines.push(line.slice(5).trim())
          }
          // Ignore id: and retry: lines
        }
      }
    } catch (err: unknown) {
      const aborted = err instanceof Error && err.name === 'AbortError'
      if (!aborted && import.meta.env.DEV) console.error('[useSSE] stream read error', err)
      if (!aborted || timedOutRef.current) lost()     // our own abort (a chat left, a finished stream) is not a loss
    } finally {
      reader.releaseLock()
      // a connection that was replaced, or is being recovered, leaves the streaming state alone
      if (!stale()) { if (timeoutRef.current) clearTimeout(timeoutRef.current); if (!recovering) setStreaming(false) }
      else if (!useChatStore.getState().activeExecutionId) setStreaming(false)
    }
  }, [
    resetTimeout, startAssistantMessage, appendTextChunk, appendReasoningChunk, applyTasks, closeOpenTasks,
    addToolCall, resolveToolCall, finalizeMessage, setStreaming,
    setWorkerDown, setApproval, setActiveExecution, addStreamError, setStepProgress,
    applyStepProgress, setStatusMessage, setProviderFallbackNotice,
    startSubagentDelegation, appendSubagentEvent, finalizeSubagentDelegation, closeOpenSubagents, closePlan, closeQuestions, addQuestion, resolveQuestion, addSuggestion, addRemoval, resolveRemoval, queryClient, recover,
  ])
  useEffect(() => { connectRef.current = connect }, [connect])

  // Only open SSE when we have BOTH a conversationId AND a fresh executionId
  useEffect(() => {
    if (!conversationId || !executionId) return
    if (connectedExecRef.current === executionId) return
    connectedExecRef.current = executionId
    // connecting to the same run again replays it: drop what this window already drew of that turn, or it would show twice
    if (startedRef.current === executionId) useChatStore.getState().reattach(executionId, useChatStore.getState().executionStartedAt)
    startedRef.current = executionId
    failuresRef.current = 0
    connect(conversationId)

    return () => {
      // eslint-disable-next-line react-hooks/exhaustive-deps -- a counter, not a DOM node: its latest value is what is wanted
      genRef.current++
      abortRef.current?.abort()
      if (timeoutRef.current) clearTimeout(timeoutRef.current)
      connectedExecRef.current = null     // coming back to this chat connects again
    }
  }, [conversationId, executionId, connect])
}
