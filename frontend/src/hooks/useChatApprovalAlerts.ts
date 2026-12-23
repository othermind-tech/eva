import { useEffect, useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ShieldQuestion } from 'lucide-react'
import { conversationsApi } from '@/api/conversations'
import { executionsApi } from '@/api/executions'
import { apiMessagesToUI, openQuestion, useChatStore } from '@/store/chatStore'
import { useAlerts } from '@/ui'
import { notifyDesktop } from '@/lib/desktopNotify'
import type { RunningExecutionSummary } from '@/types/api'
import { attachIfRunning } from './attachRunning'
import { useLoadConversationMessages } from './useLoadConversationMessages'

// A chat run that waits for the user (a tool approval, a plan to approve, the step limit) while the user is somewhere else. The chat's own
// card only shows in the chat, so without this the question goes unseen until it times out. Like a daemon's and a background helper's: a card
// for 8 seconds, then listed under the alerts button until it is answered, with Review (which opens the chat; the question comes with it),
// and a desktop banner when EVA is not in front (also for the chat on screen, whose own card cannot be seen then).

const isChatRun = (r: RunningExecutionSummary) => r.execution_mode === 'conversational' || r.execution_mode === 'plan_execute'
const WAITING: Record<string, string> = {
  awaiting_approval: 'It needs your approval to go on.',
  awaiting_plan_approval: 'Its plan needs your approval.',
  awaiting_step_extension: 'It reached its step limit and asks whether to continue.',
  awaiting_input: 'It asks you a question.',
}
const timeOf = (epochSeconds: number) => new Date(epochSeconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

/** Open a chat where it belongs (a project's chat inside its project). Its open question comes back with it. */
export function useOpenChat() {
  const load = useLoadConversationMessages()
  return async (conversationId: string) => {
    const conv = await conversationsApi.get(conversationId)
    const s = useChatStore.getState()
    if (!conv.project_id) { await load(conversationId); return }     // loading it brings the chat on screen
    s.setViewProject(conv.project_id)
    useChatStore.getState().setProjectBrowseTab('conversations')
    useChatStore.getState().setActiveConvInPlace(conversationId)
    useChatStore.getState().setProjectConvId(conversationId, conv.title ?? null)
    const { messages } = await conversationsApi.getMessages(conversationId, { limit: 100 })
    if (useChatStore.getState().activeConversationId !== conversationId) return
    useChatStore.getState().loadMessages(apiMessagesToUI(messages))
    await attachIfRunning(conversationId)
  }
}

/** Mount once in the app frame. */
export function useChatApprovalAlerts() {
  const raise = useAlerts(s => s.raise)
  const resolve = useAlerts(s => s.resolve)
  const open = useOpenChat()
  const openRef = useRef(open)
  useEffect(() => { openRef.current = open })
  const onScreen = useChatStore(s => (s.viewMode === 'conversation' || (s.viewMode === 'projects' && !!s.projectConvId) ? s.activeConversationId : null))
  const raised = useRef<Set<string>>(new Set())

  // the chat on screen: its card is drawn in the window, which may not be the one in front
  const approval = useChatStore(s => s.approval)
  useEffect(() => {
    if (approval.status === 'tool') notifyDesktop(`chat-card:${approval.event.approval_token}`, 'EVA is waiting for your approval.', `It wants to use ${approval.event.tool_name}.`)
    else if (approval.status === 'plan') notifyDesktop(`chat-plan:${approval.event.execution_id}`, 'EVA is waiting for your approval.', 'Its plan needs your approval.')
  }, [approval])

  // every pause (tool, plan, step limit) and every run's end is announced by an event, which has this list read again (useEventStream,
  // also each time the feed connects)
  // a question the model asked in the chat on screen: shown in the conversation, which may not be the window in front
  const asked = useChatStore(s => openQuestion(s.messages)?.token ?? null)
  useEffect(() => { if (asked) notifyDesktop(`chat-question:${asked}`, 'EVA is waiting for your answer.', 'It asks you a question.') }, [asked])

  const { data: running = [], refetch } = useQuery({ queryKey: ['executions-running'], queryFn: executionsApi.listRunning })
  useEffect(() => { void refetch() }, [onScreen, refetch])     // leaving a chat whose run goes on
  const waiting = running.filter(r => isChatRun(r) && r.status in WAITING && r.conversation_id !== onScreen)
  const { data: conversations = [] } = useQuery({ queryKey: ['conversations'], queryFn: conversationsApi.list, staleTime: Infinity, enabled: waiting.length > 0 })

  useEffect(() => {
    const now = new Set<string>()
    for (const r of waiting) {
      const id = `chat-approval:${r.execution_id}`
      now.add(id)
      const title = conversations.find(c => c.id === r.conversation_id)?.title
      // a question that nobody answers does not end the run: it goes on by itself (an approval, a plan or the step limit ends it)
      const until = r.expires_at ? (r.status === 'awaiting_input' ? ` EVA carries on by itself if nobody answers by ${timeOf(r.expires_at)}.` : ` It is cancelled if nobody answers by ${timeOf(r.expires_at)}.`) : ''
      const what = r.status === 'awaiting_approval' && r.tool_name ? `It wants to use ${r.tool_name}.` : r.status === 'awaiting_input' && r.removal_token ? 'It asks to remove the chats it started for finished jobs.' : WAITING[r.status]
      raise({
        id, tone: 'warn', icon: ShieldQuestion, group: 'decision', desktop: true,
        title: `${title ? `“${title}”` : 'A chat'} is waiting for you.`,
        text: `${what}${until}`,
        actions: [{ label: 'Review', primary: true, onClick: () => { void openRef.current(r.conversation_id) } }],
      })
    }
    for (const id of raised.current) if (!now.has(id)) resolve(id)     // answered, timed out, cancelled, or now on screen
    raised.current = now
  })
}
