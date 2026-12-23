import type { QueryClient } from '@tanstack/react-query'
import { taskSuggestionsApi } from '@/api/taskSuggestions'
import type { TaskSuggestion, TaskSuggestionStatus } from '@/types/api'

// The cards one chat offered, in every state, are one query per chat (`['task-suggestions', conversationId]`). The stream's
// `task_suggested` frame and the app-wide events (`task.suggested`, `task.suggestion_resolved`) keep it up to date, so a card settled in
// another window is settled here too.

const ALL: TaskSuggestionStatus[] = ['open', 'started', 'dismissed', 'withdrawn', 'expired']

export const suggestionsKey = (conversationId: string | null | undefined) => ['task-suggestions', conversationId ?? null] as const
export const conversationSuggestions = (conversationId: string) => taskSuggestionsApi.list({ conversationId, status: ALL, limit: 200 })

/** Put a card (new, or in its new state) into every list that has it, and into its own chat's list. */
export function seedSuggestion(qc: QueryClient, card: TaskSuggestion): void {
  qc.setQueriesData<TaskSuggestion[]>({ queryKey: ['task-suggestions'] }, old => old?.map(c => (c.id === card.id ? { ...c, ...card } : c)))
  const key = suggestionsKey(card.conversation_id)
  const cur = qc.getQueryData<TaskSuggestion[]>(key)
  if (cur && !cur.some(c => c.id === card.id)) qc.setQueryData(key, [card, ...cur])
  else if (!cur) void qc.invalidateQueries({ queryKey: key })     // not loaded yet: it will include this card
}
