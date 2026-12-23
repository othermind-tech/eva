import { useQuery } from '@tanstack/react-query'
import { conversationsApi } from '@/api/conversations'

// What a rewind to a message would restore (GET …/rewind-preview). Read only, so it is safe to ask for whenever a
// control needs to know "were there changes in these turns?" (the rewind dialog, the edit box, Retry). Never cached:
// the answer depends on what EVA and the user changed since.
export function useRewindPreview(conversationId: string | null, messageId: string | null, enabled = true) {
  return useQuery({
    queryKey: ['rewind-preview', conversationId, messageId],
    queryFn:  () => conversationsApi.rewindPreview(conversationId as string, messageId as string),
    enabled:  enabled && !!conversationId && !!messageId,
    staleTime: 0,
    gcTime:    0,
    retry:     false,
  })
}
