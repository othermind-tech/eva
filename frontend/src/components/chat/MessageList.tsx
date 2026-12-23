import { isPeerMessage, isSummaryMessage, type ChatMessageUI } from '@/store/chatStore'
import MessageItem from './MessageItem'
import SummaryRow from './SummaryRow'
import { InlineToolApproval } from '@/components/approval/ApprovalGate'
import { RemovalDialog } from './RemovalCard'

interface Props {
  messages:    ChatMessageUI[]
  // `undoChanges`: edit and retry can also put back the files and other changes of the removed turns (TR-08)
  onEditSend?:  (msgId: string, newText: string, undoChanges?: boolean) => void
  onRetry?:     (msgId: string, undoChanges?: boolean) => void
  onRewind?:    (msgId: string) => void
  onFork?:      (msgId: string) => void
  onSummarize?: (msgId: string) => void
}

// One message per turn: history is converted to the same shape the live stream builds (apiMessagesToUI),
// so tool calls are blocks inside the assistant message and need no grouping here.
// A summary marker (TR-08) is its own item between two turns.
export default function MessageList({ messages, onEditSend, onRetry, onRewind, onFork, onSummarize }: Props) {
  // The user message of the turn each message belongs to (what Retry cuts at)
  const turnUserIds = messages.reduce<(string | null)[]>((acc, m) => {
    const prev = acc.length ? acc[acc.length - 1] : null
    acc.push(m.role === 'user' && !isSummaryMessage(m) ? m.id : prev)
    return acc
  }, [])
  // a turn a message woke (P-30) has no message of the user's to send again: no Retry there
  const peerTurns = new Set(messages.filter(m => isPeerMessage(m)).map(m => m.id))
  return (
    <div className="u-thread">
      {messages.map((m, i) => {
        if (isSummaryMessage(m)) {
          const block = m.blocks[0]
          return block.kind === 'summary' ? <SummaryRow key={m.id} block={block} /> : null
        }
        return (
          <MessageItem
            key={m.id} message={m} turnUserId={turnUserIds[i]}
            onEditSend={onEditSend} onRetry={turnUserIds[i] && peerTurns.has(turnUserIds[i]!) ? undefined : onRetry}
            onRewind={onRewind} onFork={onFork} onSummarize={onSummarize}
          />
        )
      })}
      <InlineToolApproval />
      <RemovalDialog />
    </div>
  )
}
