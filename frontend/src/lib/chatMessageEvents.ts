import type { QueryClient } from '@tanstack/react-query'
import { MessageSquareText } from 'lucide-react'
import { conversationsApi } from '@/api/conversations'
import { attachIfRunning } from '@/hooks/attachRunning'
import { apiMessagesToUI, useChatStore } from '@/store/chatStore'
import { useAlerts } from '@/ui'
import type { EvtChatMessage } from '@/types/api'

// P-30: `chat.message` on the app-wide feed. A message between a parent chat and a child is carried by EVA, not sent on any chat's stream:
// - it woke an idle chat: a run started there on its own. The lists and the running list are read again; the chat on screen is reloaded
//   (the message is the new turn's first row) and attached to that run, as a chat opened mid-run is.
// - it was taken in by a running run: nothing here; the run's stream carries it (`message_received`, useSSE).
// - it is held (woken too many times in a row): the user is told, with a way to open the chat.

export function handleChatMessage(evt: EvtChatMessage, queryClient: QueryClient, openChat: (conversationId: string) => Promise<void>): void {
  const chat = useChatStore.getState()
  const onScreen = chat.activeConversationId === evt.to_conversation_id && !evt.to_execution_id

  if (evt.state === 'held') {
    useAlerts.getState().raise({
      id: `chat-message-held:${evt.message_id}`, tone: 'warn', icon: MessageSquareText, group: 'decision', desktop: true,
      title: `“${evt.to_name}” has a message waiting.`,
      text: `It is from “${evt.from_name}”. The chat was woken several times in a row without you, so the message waits for its next turn. Open it to carry on.`,
      actions: [{ label: 'Open chat', primary: true, resolves: true, onClick: () => { void openChat(evt.to_conversation_id) } }],
    })
    return
  }

  if (evt.state === 'delivered' && evt.how === 'woke') {
    void queryClient.invalidateQueries({ queryKey: ['executions-running'] })
    void queryClient.invalidateQueries({ queryKey: ['conversations'] })
    void queryClient.invalidateQueries({ queryKey: ['project-conversations'] })
    if (onScreen && !chat.isStreaming) void reloadAndAttach(evt.to_conversation_id)
    return
  }

}

async function reloadAndAttach(conversationId: string): Promise<void> {
  try {
    const { messages, has_more, next_cursor } = await conversationsApi.getMessages(conversationId, { limit: 100 })
    const s = useChatStore.getState()
    if (s.activeConversationId !== conversationId || s.isStreaming) return     // the user moved on, or a run is already shown
    s.setActiveExecution(null)      // the last run's id stays after it ends; attaching needs it cleared, as opening a chat does
    s.loadMessages(apiMessagesToUI(messages), has_more, next_cursor)
    await attachIfRunning(conversationId)
  } catch { /* the chat shows the message when it is next opened */ }
}
