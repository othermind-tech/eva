import { get, post } from './client'
import type { TaskSuggestion, TaskSuggestionStart, TaskSuggestionStatus } from '@/types/api'

// The model offers a task as a card (`suggest_task`); the user starts it in a new chat or dismisses it. Nothing starts without the click.
export const taskSuggestionsApi = {
  /** Cards, newest first, without their prompt. `status` is one or several (default: open). */
  list: (q: { status?: TaskSuggestionStatus[]; conversationId?: string; projectId?: string; startedConversationId?: string; limit?: number } = {}) => {
    const p = new URLSearchParams()
    if (q.status?.length) p.set('status', q.status.join(','))
    if (q.conversationId) p.set('conversation_id', q.conversationId)
    if (q.projectId) p.set('project_id', q.projectId)
    if (q.startedConversationId) p.set('started_conversation_id', q.startedConversationId)
    if (q.limit) p.set('limit', String(q.limit))
    const qs = p.toString()
    // the reply is { suggestions: [...] }, not a bare list
    return get<{ suggestions: TaskSuggestion[] }>(`/task-suggestions${qs ? `?${qs}` : ''}`).then(r => r.suggestions)
  },

  /** One card with its `prompt` (the whole first message of the new chat). */
  get: (id: string) => get<TaskSuggestion>(`/task-suggestions/${id}`),

  /** Start it: a new chat whose first message is the task, running at once. `prompt` is the user's own edit; `project_id` omitted = the offering chat's project, null = none.
   *  On any refusal (424, 403, 429) the card goes back to open; 409 = it is no longer open. */
  start: (id: string, body: { prompt?: string; project_id?: string | null } = {}) => post<TaskSuggestionStart>(`/task-suggestions/${id}/start`, body),

  dismiss: (id: string) => post<TaskSuggestion>(`/task-suggestions/${id}/dismiss`, {}),
}
