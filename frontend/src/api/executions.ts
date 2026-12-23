import { get, post } from './client'
import type { AnswerRequest, AnswerResponse, ExecutionMetrics, ExecutionStatusResponse, ExecutionSummary, RunningExecutionSummary, RemovalAnswer } from '@/types/api'

export const executionsApi = {
  // Lightweight status check (B-009) — poll this instead of /trace for status only
  getStatus: (executionId: string) =>
    get<ExecutionStatusResponse>(`/executions/${executionId}/status`),

  // Every live (non-terminal) execution for the user, chat + daemon alike —
  // used by the Electron app-close guard to decide whether to warn before quitting
  listRunning: () =>
    get<RunningExecutionSummary[]>('/executions/running'),

  // List executions with optional filters (B-021 + B-061)
  list: (options?: {
    conversationId?: string
    status?:         string
    triggeredBy?:    'conversation' | 'daemon'   // B-061
    daemonName?:     string                       // B-061
    limit?:          number
  }) => {
    const params = new URLSearchParams()
    if (options?.conversationId) params.set('conversation_id',  options.conversationId)
    if (options?.status)         params.set('execution_status', options.status)
    if (options?.triggeredBy)    params.set('triggered_by',     options.triggeredBy)
    if (options?.daemonName)     params.set('daemon_name',      options.daemonName)
    if (options?.limit)          params.set('limit',            String(options.limit))
    const qs = params.toString()
    return get<ExecutionSummary[]>(`/executions${qs ? `?${qs}` : ''}`)
  },

  // UX-03: answer (or skip) the question a run waits on. 404: no longer waiting (answered, timed out or cancelled); 422: a bad answer, with the reason in `detail`.
  answer: (executionId: string, body: AnswerRequest) =>
    post<AnswerResponse>(`/executions/${executionId}/answer`, body),

  // P-29: answer the request to remove child chats. 404: no longer waiting (answered, timed out or stopped); 403: not your run; 422: an id not in the plan.
  removal: (executionId: string, body: RemovalAnswer) =>
    post<{ status: 'removed' | 'declined' }>(`/executions/${executionId}/removal`, body),

  // Full detail endpoint — only fetch once status is completed/failed
  getMetrics: (executionId: string) => get<ExecutionMetrics>(`/executions/${executionId}/metrics`),
}
