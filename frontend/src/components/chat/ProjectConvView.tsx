import { useEffect, useRef, useState } from 'react'
import { ChevronRight, MessageSquare } from 'lucide-react'
import { useChatStore } from '@/store/chatStore'
import MessageList from './MessageList'
import MessageInput from './MessageInput'
import MessageActionsLayer from './MessageActionsLayer'
import { useMessageActions } from '@/hooks/useMessageActions'

export default function ProjectConvView({ onBack }: { onBack: () => void }) {
  const messages         = useChatStore(s => s.messages)
  const isStreaming      = useChatStore(s => s.isStreaming)
  const projectConvTitle = useChatStore(s => s.projectConvTitle)
  const messagesLoadError = useChatStore(s => s.messagesLoadError)
  const [draft, setDraft] = useState('')
  // Edit, retry, rewind, fork and summarize work in a project conversation the same way as in plain chat.
  const messageActions = useMessageActions({ setDraft })
  const { handleEditSend, handleRetry } = messageActions
  const scrollRef         = useRef<HTMLDivElement>(null)
  const bottomRef         = useRef<HTMLDivElement>(null)

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, isStreaming])

  return (
    <div className="detail">
      {/* ── Header — same pattern as DaemonEditView / AgentEditView ── */}
      <div className="detail-header">
        <button
          onClick={onBack}
          className="flex items-center gap-1 text-xs shrink-0"
          style={{ color: 'var(--text-3)', background: 'none', border: 'none', cursor: 'pointer', padding: '2px 6px 2px 0', marginRight: 4 }}
          onMouseEnter={e => (e.currentTarget.style.color = 'var(--accent)')}
          onMouseLeave={e => (e.currentTarget.style.color = 'var(--text-3)')}
        >
          <ChevronRight size={11} style={{ transform: 'rotate(180deg)' }} /> Conversations
        </button>
        <div className="dh-icon" style={{ background: 'color-mix(in srgb, var(--accent) 8%, transparent)', borderColor: 'color-mix(in srgb, var(--accent) 20%, transparent)', color: 'var(--accent)' }}>
          <MessageSquare size={20} />
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>
          <h2 className="dh-title">{projectConvTitle || 'Untitled conversation'}</h2>
          <p className="dh-sub">Project conversation</p>
        </div>
      </div>

      {/* ── Messages + input — fills remaining height ── */}
      <div style={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden', minHeight: 0 }}>
        <div ref={scrollRef} style={{ flex: 1, overflowY: 'auto' }}>
          {messages.length === 0 && messagesLoadError ? (
            <p className="text-xs text-center py-8" style={{ color: 'var(--bad)' }}>
              {messagesLoadError}
            </p>
          ) : messages.length === 0 ? (
            <p className="text-xs text-center py-8" style={{ color: 'var(--text-3)' }}>
              No messages in this conversation.
            </p>
          ) : (
            <MessageList
              messages={messages} onEditSend={handleEditSend} onRetry={handleRetry}
              onRewind={messageActions.openRewind} onFork={messageActions.fork} onSummarize={messageActions.summarize}
            />
          )}
          <div ref={bottomRef} />
        </div>
        <div className="shrink-0 px-3 pb-3 pt-2" style={{ borderTop: '1px solid var(--border)' }}>
          <MessageActionsLayer actions={messageActions} />
          <MessageInput value={draft} onChange={setDraft} />
        </div>
      </div>
    </div>
  )
}
