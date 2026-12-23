import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { CornerDownRight, MessageSquareText } from 'lucide-react'
import { peerLabel } from '@/lib/peerMessage'
import { useOpenChat } from '@/hooks/useChatApprovalAlerts'
import type { PeerMessageBlock } from '@/store/chatStore'

// P-30: a message from the parent chat, a child chat or a background helper. Never the user's own bubble: a quoted block with the sender
// as its label. A chat's name (the parent's or a child's) opens that chat; a helper's is plain text, as is the parent's on rows from before
// the backend sent `detail` (they name no id).
export function PeerMessageCard({ block }: { block: PeerMessageBlock }) {
  const open = useOpenChat()
  const canOpen = block.sender !== 'helper' && !!block.senderId
  const Icon = block.report ? CornerDownRight : MessageSquareText
  return (
    <div className="u-peer" role="note" aria-label={`${peerLabel(block)}${block.name ? ` ${block.name}` : ''}`}>
      <div className="u-peer-head">
        <Icon size={13} aria-hidden />
        <span>{peerLabel(block)}</span>
        {block.name && (canOpen
          ? <button type="button" className="u-sg-link u-peer-name" onClick={() => { void open(block.senderId!) }}>{block.name}</button>
          : <b className="u-peer-name">{block.name}</b>)}
      </div>
      {block.text && (
        <div className="eva-prose message-chunk u-peer-text">
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{block.text}</ReactMarkdown>
        </div>
      )}
    </div>
  )
}
