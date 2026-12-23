import { useState } from 'react'
import { Lightbulb, Play } from 'lucide-react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { taskSuggestionsApi } from '@/api/taskSuggestions'
import { extractErrorDetail } from '@/lib/errors'
import { conversationSuggestions, seedSuggestion, suggestionsKey } from '@/lib/taskSuggestions'
import { useChatStore, type SuggestionBlock } from '@/store/chatStore'
import { useOpenChat } from '@/hooks/useChatApprovalAlerts'
import type { APIError, TaskSuggestion } from '@/types/api'
import { Button } from '@/ui'

// The model offers a task as a card while it works on something else. It does not wait: the run goes on. One click starts the task in a
// NEW chat (its first message is the task, running at once; this chat stays as it is), or dismisses the card. The model can withdraw a
// stale card, and a rewind past the turn withdraws it too (and undoing the rewind puts it back). What became of a card is the server's state.

export default function SuggestionCard({ block }: { block: SuggestionBlock }) {
  const conversationId = useChatStore(s => s.activeConversationId)
  const { data } = useQuery({
    queryKey: suggestionsKey(conversationId), queryFn: () => conversationSuggestions(conversationId!),
    enabled: !!conversationId, staleTime: 30_000,
  })
  const card = data?.find(c => c.id === block.suggestionId)
  // not known (loading, or already deleted by age): only what was offered
  if (!card) return <SettledLine icon text={`Suggested a task: ${block.title}`} />
  if (card.status === 'open') return <OpenCard card={card} />
  return <SettledCard card={card} />
}

function SettledLine({ text }: { icon?: boolean; text: string }) {
  return <div className="u-sg-line"><Lightbulb size={12} aria-hidden /><span>{text}</span></div>
}

function SettledCard({ card }: { card: TaskSuggestion }) {
  const openChat = useOpenChat()
  if (card.status === 'started' && card.started_conversation_id) {
    const id = card.started_conversation_id
    return (
      <div className="u-sg-line">
        <Play size={12} aria-hidden />
        <span>Started in a new chat: <b>{card.title}</b></span>
        <button type="button" className="u-sg-link" onClick={() => { void openChat(id) }}>Open chat</button>
      </div>
    )
  }
  const why = card.status === 'dismissed' ? 'You dismissed this suggestion'
    : card.status === 'expired' ? 'This suggestion expired'
    : card.resolved_by === 'rewind' ? 'Withdrawn when you rewound this conversation'
    : 'The model withdrew this suggestion'
  return <SettledLine text={`${why}: ${card.title}${card.status === 'withdrawn' && card.resolution_note && card.resolved_by === 'model' ? ` (${card.resolution_note})` : ''}`} />
}

function OpenCard({ card }: { card: TaskSuggestion }) {
  const qc = useQueryClient()
  const [busy, setBusy] = useState<'start' | 'dismiss' | null>(null)
  const [error, setError] = useState<string | null>(null)

  const act = async (kind: 'start' | 'dismiss') => {
    setBusy(kind); setError(null)
    try {
      if (kind === 'dismiss') seedSuggestion(qc, await taskSuggestionsApi.dismiss(card.id))
      else {
        // no body: the task's own message, in the project of the chat that offered it
        const r = await taskSuggestionsApi.start(card.id)
        seedSuggestion(qc, r.suggestion)
        void qc.invalidateQueries({ queryKey: ['conversations'] })       // the new chat shows in the list
        void qc.invalidateQueries({ queryKey: ['executions-running'] })
      }
    } catch (e) {
      const status = (e as APIError | undefined)?.status
      if (status === 409 || status === 404) {
        setError(status === 409 ? 'This suggestion is no longer open.' : 'This suggestion is gone.')
        void qc.invalidateQueries({ queryKey: suggestionsKey(card.conversation_id) })
      } else setError(extractErrorDetail(e, 'Could not do that. Check the connection and try again.'))     // a refusal leaves the card open
    } finally { setBusy(null) }
  }

  // Layout: a header strip, the title, the description, then Dismiss and Start task in the footer
  // (Dismiss is a button, not a × by the title). Same size and
  // place as the question card (480px, centred). No Options for now: choosing the project, editing the first message and per-chat settings
  // wait for a per-chat settings layer on the backend.
  return (
    <div className="u-qp-wrap">
      <section className="u-qp u-sg" aria-label="The model suggests a task">
        <div className="u-qp-head"><span className="u-qp-q">Suggested task</span></div>
        <div className="u-sg-body">
          <span className="u-sg-title">{card.title}</span>
          {card.description && <p className="u-sg-desc">{card.description}</p>}
          {error && <div className="u-inline-note u-bad" role="alert">{error}</div>}
        </div>
        <div className="u-qp-foot">
          <span className="u-grow" />
          <Button size="sm" loading={busy === 'dismiss'} disabled={busy !== null} onClick={() => { void act('dismiss') }}>Dismiss</Button>
          <Button size="sm" variant="primary" loading={busy === 'start'} disabled={busy !== null} onClick={() => { void act('start') }}>Start task</Button>
        </div>
      </section>
    </div>
  )
}
