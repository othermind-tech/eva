import { useChatStore, type TaskListUI } from '@/store/chatStore'
import { mainList } from '@/lib/tasks'

/** The checklist of the latest run of the open conversation: the main agent's list, and whether that run is still going. */
export function useRunTasks(): { list: TaskListUI | undefined; running: boolean; messageId: string | null } {
  const messages = useChatStore(s => s.messages)
  const streamingMsgId = useChatStore(s => s.streamingMsgId)
  const isStreaming = useChatStore(s => s.isStreaming)
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i]
    if (m.role !== 'assistant') continue
    const list = mainList(m.tasks)
    if (list) return { list, running: isStreaming && streamingMsgId === m.id, messageId: m.id }
    // a newer message without a list means the latest run made none
    return { list: undefined, running: false, messageId: null }
  }
  return { list: undefined, running: false, messageId: null }
}
