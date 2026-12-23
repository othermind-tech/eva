import client, { get, del, patch, post } from './client'
import type {
  Conversation, DeleteConversationResult, DeletePreview, PaginatedMessagesResponse, PromoteResponse,
  RewindPreview, RewindRequest, RewindResult, RewindState, UndoRewindResult, ForkResult, SummarizeFromResult,
} from '@/types/api'

export type ExportFormat = 'json' | 'markdown' | 'text'

const EXT: Record<ExportFormat, string> = { json: 'json', markdown: 'md', text: 'txt' }

export async function exportConversation(
  conversationId: string,
  format: ExportFormat,
  includeToolCalls = true,
): Promise<void> {
  const res = await client.get(`/conversations/${conversationId}/export`, {
    params:       { format, include_tool_calls: includeToolCalls },
    responseType: 'blob',
  })

  // Prefer the server-provided filename from Content-Disposition
  const cd       = (res.headers['content-disposition'] as string | undefined) ?? ''
  const nameMatch = cd.match(/filename[^;=\n]*=["']?([^"';\n]+)["']?/)
  const filename  = nameMatch?.[1]?.trim()
    ?? `conversation_${conversationId}.${EXT[format]}`

  const url = URL.createObjectURL(res.data as Blob)
  const a   = Object.assign(document.createElement('a'), { href: url, download: filename })
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
}

export const conversationsApi = {
  list: () =>
    get<Conversation[]>('/conversations'),

  get: (conversationId: string) =>
    get<Conversation>(`/conversations/${conversationId}`),

  // V4.1 (B-013): Now returns paginated envelope {messages, has_more, next_cursor}
  // Use ?limit= and ?before= for pagination. Default limit=100.
  getMessages: (conversationId: string, options?: { limit?: number; before?: string }) => {
    const params = new URLSearchParams()
    if (options?.limit) params.set('limit', String(options.limit))
    if (options?.before) params.set('before', options.before)
    const qs = params.toString()
    return get<PaginatedMessagesResponse>(
      `/conversations/${conversationId}/messages${qs ? `?${qs}` : ''}`
    )
  },

  // V3.3 (B-015): Rename a conversation
  rename: (conversationId: string, title: string) =>
    patch<Conversation>(`/conversations/${conversationId}`, { title }),

  // B-054: Per-conversation system prompt
  setSystemPrompt: (conversationId: string, systemPrompt: string) =>
    patch<Conversation>(`/conversations/${conversationId}`, { system_prompt: systemPrompt }),

  // Truncate conversation history from fromMessageId onwards (inclusive).
  // Called before edit/retry to keep the backend DB in sync with UI truncation.
  // `undoChanges` (TR-08): also put back the files and other changes EVA made in the removed turns. Off by default:
  // the changes stay and the model is told what is still in place.
  truncateFrom: (conversationId: string, fromMessageId: string, undoChanges = false) =>
    del<{ deleted: number }>(
      `/conversations/${conversationId}/messages?from_message_id=${encodeURIComponent(fromMessageId)}${undoChanges ? '&undo_changes=true' : ''}`
    ),

  // TR-08 / TR-09: rewind. Every message id is a turn's user message (the backend cuts at the start of the turn).
  rewindPreview: (conversationId: string, toMessageId: string) =>
    get<RewindPreview>(`/conversations/${conversationId}/rewind-preview`, { params: { to: toMessageId } }),

  rewind: (conversationId: string, body: RewindRequest) =>
    post<RewindResult>(`/conversations/${conversationId}/rewind`, body),

  rewindState: (conversationId: string) =>
    get<RewindState>(`/conversations/${conversationId}/rewind/state`),

  undoRewind: (conversationId: string) =>
    post<UndoRewindResult>(`/conversations/${conversationId}/rewind/undo`),

  fork: (conversationId: string, body: { from_message_id: string; include_turn?: boolean; title?: string }) =>
    post<ForkResult>(`/conversations/${conversationId}/fork`, body),

  summarizeFrom: (conversationId: string, fromMessageId: string) =>
    post<SummarizeFromResult>(`/conversations/${conversationId}/summarize-from`, { from_message_id: fromMessageId }),

  // DB-05: what deleting would take with it. `deleteAttachmentIds` is the library files to delete too: an empty list keeps every file;
  // leave it out (undefined) only when the dialog was skipped because of the user's standing choice, and the server applies that choice.
  deletePreview: (conversationId: string) =>
    get<DeletePreview>(`/conversations/${conversationId}/delete-preview`),

  // P-29: `children` also removes the chats this one started (to the trash, or deleted when too large); without it they stay. 422: an id not in the plan.
  delete: (conversationId: string, deleteAttachmentIds?: string[], children?: { remove_set_up: string[]; keep_chats: string[] }) => {
    const body = { ...(deleteAttachmentIds ? { delete_attachment_ids: deleteAttachmentIds } : {}), ...(children ? { remove_children: true, ...children } : {}) }
    return del<DeleteConversationResult>(`/conversations/${conversationId}`, Object.keys(body).length ? { data: body } : undefined)
  },

  deleteAllPreview: () => get<DeletePreview>('/conversations/all/delete-preview'),

  deleteAll: (deleteAttachmentIds?: string[]) =>
    del<DeleteConversationResult>('/conversations', deleteAttachmentIds ? { data: { delete_attachment_ids: deleteAttachmentIds } } : undefined),

  // B-075 (V5.2): Attach conversation to project (Scenario 1) or copy files (Scenario 2)
  // Omit `files` (or pass []) for Scenario 1 (attach); pass filenames for Scenario 2 (file copy)
  promote: (conversationId: string, projectId: string, files?: string[]) =>
    post<PromoteResponse>(`/conversations/${conversationId}/promote`, {
      project_id: projectId,
      ...(files?.length ? { files } : {}),
    }),
}
