import { useEffect } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2, History, X, Info, AlertTriangle } from 'lucide-react'
import { conversationsApi } from '@/api/conversations'
import { useChatStore } from '@/store/chatStore'
import type { MessageActions } from '@/hooks/useMessageActions'
import RewindDialog from './RewindDialog'

// The part of rewind / fork / Summarize from here that is not on a message: the Rewind dialog, the Undo bar and the
// notes that say what just happened. Put it just above the message box of a view that uses useMessageActions().
export default function MessageActionsLayer({ actions }: { actions: MessageActions }) {
  const convId      = useChatStore(s => s.activeConversationId)
  const messages    = useChatStore(s => s.messages)
  const isStreaming = useChatStore(s => s.isStreaming)
  const queryClient = useQueryClient()

  // Whether the last rewind can still be undone. It stays open only until the next message is sent, so ask again
  // whenever a response starts (the backend closes it then).
  const { data: state } = useQuery({
    queryKey: ['rewind-state', convId],
    queryFn:  () => conversationsApi.rewindState(convId as string),
    enabled:  !!convId && !isStreaming,
    staleTime: 0,
    retry: false,
  })
  useEffect(() => {
    if (isStreaming && convId) void queryClient.invalidateQueries({ queryKey: ['rewind-state', convId] })
  }, [isStreaming, convId, queryClient])

  const { rewindFor, lastRewind, notes, busy } = actions
  const showUndo = !isStreaming && !!state?.can_undo

  // The dialog's message and how many messages a conversation rewind would remove (this one and all after it).
  const idx = rewindFor ? messages.findIndex(m => m.id === rewindFor) : -1
  const target = idx >= 0 ? messages[idx] : null
  const originalText = target ? target.blocks.filter(b => b.kind === 'text').map(b => (b.kind === 'text' ? b.content : '')).join('\n\n') : ''

  return (
    <>
      {rewindFor && convId && target && (
        <RewindDialog
          conversationId={convId}
          messageId={rewindFor}
          originalText={originalText}
          messageCount={messages.slice(idx).filter(m => m.role === 'user').length}
          onClose={actions.closeRewind}
          onDone={(res, text, count) => { void actions.finishRewind(res, text, count) }}
        />
      )}

      {(showUndo || notes.length > 0 || busy === 'fork' || busy === 'summarize') && (
        <div className="max-w-3xl mx-auto w-full" style={{ display: 'flex', flexDirection: 'column', gap: 6, padding: '0 0 8px' }}>
          {busy === 'fork' && <Status text="Forking this conversation…" />}
          {busy === 'summarize' && <Status text="Summarizing from here…" />}

          {showUndo && (
            <div className="flex items-center gap-2.5" style={{ padding: '7px 12px', borderRadius: 'var(--r-ctl)', background: 'var(--surface-1)', border: '1px solid var(--border)', fontSize: 'var(--fs-sm)', color: 'var(--text-2)' }}>
              <History size={13} style={{ color: 'var(--accent)', flexShrink: 0 }} />
              <span style={{ flex: 1, minWidth: 0 }}>
                {lastRewind && lastRewind.conversationId === convId ? lastRewind.line : 'This conversation was rewound.'}
                <span style={{ color: 'var(--text-3)' }}> You can undo it until you send the next message.</span>
              </span>
              <button className="btn ghost" style={{ fontSize: 'var(--fs-xs)', padding: '3px 10px' }} disabled={busy === 'undo'} onClick={() => { void actions.undoRewind() }}>
                {busy === 'undo' ? <><Loader2 size={10} className="u-spin" /> Undoing…</> : 'Undo'}
              </button>
            </div>
          )}

          {notes.map(n => (
            <div
              key={n.id}
              className="flex items-start gap-2"
              style={{
                padding: '7px 12px', borderRadius: 'var(--r-ctl)', fontSize: 'var(--fs-sm)', lineHeight: 1.5,
                background: n.tone === 'error' ? 'var(--bad-bg)' : 'var(--surface-1)',
                border: `1px solid ${n.tone === 'error' ? 'color-mix(in srgb, var(--bad) 30%, transparent)' : n.tone === 'warn' ? 'color-mix(in srgb, var(--warn) 30%, transparent)' : 'var(--border)'}`,
                color: n.tone === 'error' ? 'var(--bad)' : n.tone === 'warn' ? 'var(--warn)' : 'var(--text-2)',
              }}
            >
              {n.tone === 'info' ? <Info size={13} style={{ marginTop: 2, flexShrink: 0 }} /> : <AlertTriangle size={13} style={{ marginTop: 2, flexShrink: 0 }} />}
              <div style={{ flex: 1, minWidth: 0 }}>
                {n.text}
                {n.lines && n.lines.map((l, i) => <div key={i} style={{ fontSize: 'var(--fs-xs)', fontFamily: 'var(--font-mono)', wordBreak: 'break-all' }}>{l}</div>)}
              </div>
              <button className="icon-btn" aria-label="Dismiss" onClick={() => actions.dismissNote(n.id)}><X size={12} /></button>
            </div>
          ))}
        </div>
      )}
    </>
  )
}

function Status({ text }: { text: string }) {
  return (
    <div className="flex items-center gap-2" style={{ padding: '7px 12px', borderRadius: 'var(--r-ctl)', background: 'var(--surface-1)', border: '1px solid var(--border)', fontSize: 'var(--fs-sm)', color: 'var(--text-3)' }}>
      <Loader2 size={12} className="u-spin" /> {text}
    </div>
  )
}
