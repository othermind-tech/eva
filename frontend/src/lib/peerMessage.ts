// P-30: a message from a parent chat, a child chat or a background helper, as the backend writes it into the receiver's record. The row's
// `content` is what the receiving model reads: one line in brackets naming the sender, one line telling the model what it is, a blank line,
// the text, and any paths it names. The user sees the sender as a label and the text; the line meant for the model is left out.

import type { PeerMessageDetail } from '@/types/api'

export type PeerSender = 'parent' | 'child' | 'helper'

export interface PeerMessage {
  sender: PeerSender
  /** "Report": a child's own report when its job ended. "Message": anything sent on purpose. */
  report: boolean
  name: string
  /** The sending chat's id (parent or child: the label opens it), or a helper's run id. Rows without `detail` name no parent. */
  senderId: string | null
  text: string
  /** the message's own id (`detail.message_id`): the same on the history row and the stream frame, so one is never shown twice */
  messageId?: string | null
}

const HEAD = /^\[(Message|Report) from your (parent chat|child chat|background helper) "(.*)"(?: \(id ([^)\s]+)\))?\]$/

export function parsePeerMessage(content: string): PeerMessage {
  const lines = content.split('\n')
  const m = HEAD.exec(lines[0]?.trim() ?? '')
  if (!m) return { sender: 'child', report: false, name: '', senderId: null, text: content }
  const blank = content.indexOf('\n\n')
  return {
    sender: m[2] === 'parent chat' ? 'parent' : m[2] === 'child chat' ? 'child' : 'helper',
    report: m[1] === 'Report',
    name: m[3],
    senderId: m[4] ?? null,
    text: blank >= 0 ? content.slice(blank + 2).trim() : lines.slice(2).join('\n').trim(),
  }
}

/** The message from its `detail` (rows and frames since the backend's follow-up); the bracket line only for older rows. */
export function peerMessageOf(content: string, detail?: Partial<PeerMessageDetail> | Record<string, unknown> | null): PeerMessage {
  const parsed = parsePeerMessage(content)
  const d = (detail ?? {}) as Partial<PeerMessageDetail>
  if (!d.direction || !d.from_conversation_id) return parsed
  const helper = d.direction === 'to_parent' && !!d.from_execution_id
  return {
    sender: d.direction === 'to_child' ? 'parent' : helper ? 'helper' : 'child',
    report: d.kind ? d.kind === 'report' : parsed.report,
    name: d.from_name || parsed.name,
    senderId: helper ? (d.from_execution_id ?? null) : d.from_conversation_id,
    text: parsed.text,
    messageId: d.message_id ?? null,
  }
}

const WHO: Record<PeerSender, string> = { parent: 'the parent chat', child: 'the child chat', helper: 'the background helper' }

/** "Message from the parent chat" / "Report from the child chat" (the name is shown beside it). */
export function peerLabel(m: Pick<PeerMessage, 'sender' | 'report'>): string {
  return `${m.report ? 'Report' : 'Message'} from ${WHO[m.sender]}`
}
