import React, { useState, useCallback, useRef } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import rehypeHighlight from 'rehype-highlight'
import { isPeerMessage, useChatStore, type ChatMessageUI, type ContentBlock } from '@/store/chatStore'
import ToolCallCard from './ToolCallCard'
import CoordinatorPhaseCard from './CoordinatorPhaseCard'
import ReasoningBlock from './ReasoningBlock'
import SubagentActivityCard from './SubagentActivityCard'
import SensitiveMemoryCard from './SensitiveMemoryCard'
import PlanTraceCard from './PlanTraceCard'
import QuestionCard from './QuestionCard'
import { RemovalRecord } from './RemovalCard'
import { PeerMessageCard } from './PeerMessageCard'
import SuggestionCard from './SuggestionCard'
import DelegationLines from './DelegationLines'
import InlineDisclosure from './InlineDisclosure'
import ActivityGroup from './ActivityGroup'
import { groupBlocks } from '@/lib/activity'
import MessageMenu from './MessageMenu'
import UndoChangesChoice from './UndoChangesChoice'
import { formatDate, formatTokens } from '@/lib/utils'
import { useSessionStore } from '@/store/sessionStore'
import { Copy, Check, AlertTriangle, Info, Pencil, Plus, RotateCcw } from 'lucide-react'
import { cn } from '@/lib/utils'
import { mainList } from '@/lib/tasks'
import { Badge, Button, IconButton, Textarea } from '@/ui'

interface Props {
  message:      ChatMessageUI
  turnUserId?:  string | null   // the user message of this message's turn (what Retry cuts at)
  onEditSend?:  (msgId: string, newText: string, undoChanges?: boolean) => void
  onRetry?:     (msgId: string, undoChanges?: boolean) => void
  onRewind?:    (msgId: string) => void
  onFork?:      (msgId: string) => void
  onSummarize?: (msgId: string) => void
}

// ── Clipboard helper ──────────────────────────────────────────────────────────
function useCopy() {
  const [copiedKey, setCopiedKey] = useState<string | null>(null)
  const copy = useCallback(async (text: string, key: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopiedKey(key)
      setTimeout(() => setCopiedKey(null), 2000)
    } catch { /* ignore */ }
  }, [])
  return { copiedKey, copy }
}

// ── Extract plain text from content blocks ───────────────────────────────────
function getTextContent(blocks: ContentBlock[]): string {
  return blocks
    .filter(b => b.kind === 'text')
    .map(b => b.content)
    .join('\n\n')
}

// ── Extract text from React children (for code block copy) ───────────────────
function extractChildText(node: React.ReactNode): string {
  if (typeof node === 'string') return node
  if (typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(extractChildText).join('')
  if (React.isValidElement(node)) return extractChildText((node.props as { children?: React.ReactNode }).children)
  return ''
}

// ── Code block with copy button ───────────────────────────────────────────────
function CodeBlock({ children, ...props }: React.HTMLAttributes<HTMLPreElement>) {
  const [copied, setCopied] = useState(false)
  const text = extractChildText(children)

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(text.replace(/\n$/, ''))
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch { /* ignore */ }
  }

  return (
    <div className="relative group/code">
      <pre {...props}>
        {children}
      </pre>
      <button
        onClick={handleCopy}
        className="conv-actions absolute top-2.5 right-2.5 w-7 h-7 rounded-md flex items-center justify-center transition-all duration-150 opacity-0 group-hover/code:opacity-100"
        style={{
          background: 'var(--surface-2)',
          border: '1px solid var(--border)',
          color: copied ? 'var(--ok)' : 'var(--text-3)',
        }}
        title={copied ? 'Copied!' : 'Copy code'}
      >
        {copied ? <Check size={11} /> : <Copy size={11} />}
      </button>
    </div>
  )
}

// ── Main component ────────────────────────────────────────────────────────────
export default function MessageItem({ message, turnUserId, onEditSend, onRetry, onRewind, onFork, onSummarize }: Props) {
  const { role, blocks, usage, createdAt, id, tasks } = message
  const conversationId  = useChatStore(s => s.activeConversationId)
  const [undoChanges, setUndoChanges] = useState(false)   // edit: also put back the changes of the removed turns
  // P-30: a turn started by a message from the parent, a child or a helper is drawn on EVA's side, without the user's edit actions
  const isUser     = role === 'user' && !isPeerMessage(message)
  const isStreaming = useChatStore(s => s.streamingMsgId === id && s.isStreaming)
  const globalStreaming = useChatStore(s => s.isStreaming)
  const toggleReasoning = useChatStore(s => s.toggleReasoning)
  const sessionProvider = useSessionStore(s => s.config.provider)

  const [editing, setEditing]   = useState(false)
  const [editText, setEditText] = useState('')
  const editRef = useRef<HTMLTextAreaElement>(null)
  const { copiedKey, copy }     = useCopy()

  const startEdit = () => {
    setEditText(textContent)
    setUndoChanges(false)
    setEditing(true)
    setTimeout(() => {
      if (editRef.current) {
        editRef.current.focus()
        editRef.current.selectionStart = editRef.current.value.length
      }
    }, 0)
  }

  const cancelEdit = () => setEditing(false)

  const submitEdit = () => {
    const trimmed = editText.trim()
    if (!trimmed || !onEditSend) return
    onEditSend(id, trimmed, undoChanges)
    setEditing(false)
  }

  const textContent  = getTextContent(blocks)
  const hasText      = textContent.length > 0
  // the dots only until the first sign of work: a group of work brings its own live line
  const hasWork      = blocks.some(b => b.kind === 'tool_call' || b.kind === 'reasoning' || b.kind === 'subagent_activity')
  const showThinking = isStreaming && !hasText && !isUser && !hasWork

  // Pre-compute for CoordinatorPhaseCard pending view — live count of delegated subagents
  const subagentCount = blocks.filter(b => b.kind === 'subagent_activity').length

  const hasChecklist = !!mainList(tasks)
  const items = groupBlocks(blocks, { hasChecklist })
  const renderBlock = (block: ContentBlock, idx: number) => (
    <BlockRenderer
      block={block}
      subagentCount={subagentCount}
      hasChecklist={hasChecklist}
      hasLiveDelegations={blocks.some(b => b.kind === 'subagent_activity')}
      hasPlanChecklist={mainList(tasks)?.source === 'plan'}
      answerText={block.kind === 'plan_trace' ? blocks.map(b => (b.kind === 'text' ? b.content : '')).join('\n') : undefined}
      onToggleReason={() => toggleReasoning(id, idx)}
      onRetry={onRetry ? (undo) => onRetry(id, undo) : undefined}
      retryTurnId={turnUserId ?? null}
      conversationId={conversationId}
    />
  )

  return (
    <div className={cn('u-msg', isUser ? 'u-msg-user' : 'u-msg-asst', isStreaming && !isUser && 'u-streaming')}>
      {/* Thinking dots: shown before the first token arrives */}
      {showThinking && (
        <div className="u-thinking" role="status" aria-label="EVA is thinking">
          <span className="thinking-dot" style={{ '--delay': '0ms' } as React.CSSProperties} />
          <span className="thinking-dot" style={{ '--delay': '180ms' } as React.CSSProperties} />
          <span className="thinking-dot" style={{ '--delay': '360ms' } as React.CSSProperties} />
          <span className="u-faint" style={{ fontSize: 'var(--fs-xs)' }}>generating</span>
        </div>
      )}

      {/* Content blocks, or the inline edit form for a user message */}
      {isUser && editing ? (
        <div className="u-col" style={{ gap: 8 }}>
          <Textarea
            ref={editRef}
            value={editText}
            aria-label="Edit message"
            onChange={e => setEditText(e.target.value)}
            onKeyDown={e => {
              if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submitEdit() }
              if (e.key === 'Escape') cancelEdit()
            }}
            rows={Math.max(2, editText.split('\n').length)}
          />
          <UndoChangesChoice conversationId={conversationId} messageId={id} checked={undoChanges} onChange={setUndoChanges} />
          <div className="u-row" style={{ justifyContent: 'flex-end' }}>
            <Button onClick={cancelEdit}>Cancel</Button>
            <Button variant="primary" onClick={submitEdit} disabled={!editText.trim()}>Send</Button>
          </div>
        </div>
      ) : (
        <div className="u-col" style={{ gap: 12 }}>
          {items.map((item, at) => item.type === 'group' ? (
            // consecutive work folds into one line; the last one is the live line while the turn streams
            <ActivityGroup key={item.key} members={item.members} live={isStreaming && at === items.length - 1} render={renderBlock} />
          ) : (
            <React.Fragment key={item.idx}>{renderBlock(item.block, item.idx)}</React.Fragment>
          ))}
        </div>
      )}
      {/* the blinking cursor belongs at the end of streaming text, not under the live line of a group of work */}
      {isStreaming && hasText && items[items.length - 1]?.type !== 'group' && <span className="streaming-cursor" />}

      {/* Token usage footer */}
      {usage && !isUser && (
        <div className="u-usage">
          <span style={{ fontVariantNumeric: 'tabular-nums' }}>↑ {formatTokens(usage.prompt_tokens ?? 0)} · ↓ {formatTokens(usage.completion_tokens ?? 0)} · {formatTokens(usage.total_tokens ?? 0)} total</span>
          {/* Fallback indicator: only shown when a different provider actually answered */}
          {usage.provider && usage.provider !== sessionProvider && (
            <Badge tone="accent" className="u-mono" title={`Answered via ${usage.provider} / ${usage.model}`}>via {usage.model ?? usage.provider}</Badge>
          )}
        </div>
      )}

      {/* Hover actions */}
      {!isStreaming && !editing && textContent && (
        <div className="u-msg-actions">
          <span className="u-faint u-ts">{formatDate(createdAt.toISOString())}</span>
          {isUser && onEditSend && !globalStreaming && <IconButton label="Edit message" onClick={startEdit}><Pencil size={14} /></IconButton>}
          {isUser && !globalStreaming && (
            <MessageMenu
              onRewind={onRewind ? () => onRewind(id) : undefined}
              onFork={onFork ? () => onFork(id) : undefined}
              onSummarize={onSummarize ? () => onSummarize(id) : undefined}
            />
          )}
          <IconButton label={copiedKey === id ? 'Copied!' : 'Copy message'} onClick={() => copy(textContent, id)} style={{ color: copiedKey === id ? 'var(--ok)' : undefined }}>
            {copiedKey === id ? <Check size={14} /> : <Copy size={14} />}
          </IconButton>
        </div>
      )}
    </div>
  )
}
// ── Sensitive memory placeholder parser (B-033) ───────────────────────────────
// Backend injects [SENSITIVE: entry_id=<id> scope_key=<key> — ...] into agent
// response text when memory_recall hits a gated entry. We parse and replace it
// with the interactive SensitiveMemoryCard component.
const SENSITIVE_RE = /\[SENSITIVE:\s*entry_id=(\S+)\s+scope_key=(\S+)[^\]]*\]/g

interface SensitiveSegment { type: 'sensitive'; entryId: string; scopeKey: string }
interface TextSegment       { type: 'text';      text: string }
type TextWithSensitive = (TextSegment | SensitiveSegment)[]

function parseTextWithSensitive(content: string): TextWithSensitive {
  const segments: TextWithSensitive = []
  let lastIndex = 0
  let match: RegExpExecArray | null

  SENSITIVE_RE.lastIndex = 0
  while ((match = SENSITIVE_RE.exec(content)) !== null) {
    if (match.index > lastIndex) {
      segments.push({ type: 'text', text: content.slice(lastIndex, match.index) })
    }
    segments.push({ type: 'sensitive', entryId: match[1], scopeKey: match[2] })
    lastIndex = match.index + match[0].length
  }
  if (lastIndex < content.length) {
    segments.push({ type: 'text', text: content.slice(lastIndex) })
  }
  return segments
}

// ── Block renderer ────────────────────────────────────────────────────────────
interface BlockProps {
  block:             ContentBlock
  subagentCount:     number
  /** The run has a checklist (shown in the Run panel): the generic task_list card would repeat it. */
  hasChecklist?:     boolean
  /** This message has the stream's own delegation lines: do not draw them again from the record. */
  hasLiveDelegations?: boolean
  /** The checklist is the plan's own steps: the plan card does not list them again. */
  hasPlanChecklist?: boolean
  answerText?:       string
  onToggleReason:    () => void
  onRetry?:          (undoChanges?: boolean) => void
  retryTurnId?:      string | null
  conversationId?:   string | null
}

// Retry, with the choice to also undo the changes EVA made in the turn being retried. The choice only appears when
// the turn made changes that can be put back (default: keep them).
function RetryControl({ onRetry, turnId, conversationId }: { onRetry: (undoChanges?: boolean) => void; turnId: string | null; conversationId: string | null }) {
  const [undo, setUndo] = useState(false)
  return (
    <div className="flex items-center gap-2 flex-wrap flex-shrink-0">
      {turnId && <UndoChangesChoice conversationId={conversationId} messageId={turnId} checked={undo} onChange={setUndo} />}
      <button
        onClick={() => onRetry(undo)}
        className="flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium transition-colors duration-150 flex-shrink-0"
        style={{
          background: 'color-mix(in srgb, var(--bad) 10%, transparent)',
          border: '1px solid color-mix(in srgb, var(--bad) 30%, transparent)',
          color: 'var(--bad)',
        }}
        title="Retry last message"
      >
        <RotateCcw size={10} />
        Retry
      </button>
    </div>
  )
}

function BlockRenderer({ block, subagentCount, hasChecklist, hasLiveDelegations, hasPlanChecklist, answerText, onToggleReason, onRetry, retryTurnId, conversationId }: BlockProps) {
  if (block.kind === 'text') {
    const segments = parseTextWithSensitive(block.content)
    const hasSensitive = segments.some(s => s.type === 'sensitive')

    // Fast path — no sensitive placeholders; render markdown as-is
    if (!hasSensitive) {
      return (
        <div className="eva-prose message-chunk">
          <ReactMarkdown
            remarkPlugins={[remarkGfm]}
            rehypePlugins={[rehypeHighlight]}
            components={{
              pre: ({ children, ...props }) => (
                <CodeBlock {...props}>{children}</CodeBlock>
              ),
            }}
          >
            {block.content}
          </ReactMarkdown>
        </div>
      )
    }

    // Mixed path — interleave markdown chunks with SensitiveMemoryCard
    return (
      <div className="flex flex-col gap-2">
        {segments.map((seg, i) => {
          if (seg.type === 'sensitive') {
            return (
              <SensitiveMemoryCard
                key={`sensitive-${i}`}
                entryId={seg.entryId}
                scopeKey={seg.scopeKey}
              />
            )
          }
          // Only render non-empty text segments
          const trimmed = seg.text.trim()
          if (!trimmed) return null
          return (
            <div key={`text-${i}`} className="eva-prose message-chunk">
              <ReactMarkdown
                remarkPlugins={[remarkGfm]}
                rehypePlugins={[rehypeHighlight]}
                components={{
                  pre: ({ children, ...props }) => (
                    <CodeBlock {...props}>{children}</CodeBlock>
                  ),
                }}
              >
                {seg.text}
              </ReactMarkdown>
            </div>
          )
        })}
      </div>
    )
  }

  if (block.kind === 'plan_trace') {
    return <PlanTraceCard block={block} hideStepList={hasPlanChecklist} answerText={answerText} />
  }

  if (block.kind === 'reasoning') {
    return (
      <ReasoningBlock
        content={block.content}
        collapsed={block.collapsed}
        onToggle={onToggleReason}
      />
    )
  }

  if (block.kind === 'question') return <QuestionCard block={block} />
  if (block.kind === 'suggestion') return <SuggestionCard block={block} />
  if (block.kind === 'removal') return <RemovalRecord block={block} />
  if (block.kind === 'peer_message') return <PeerMessageCard block={block} />

  if (block.kind === 'tool_call') {
    // UX-03: the model's question is shown as the question card (its own block), not as a tool call
    if (block.tool_name === 'ask_user') return null
    // P-29: the request to remove child chats is shown as its own record (the dialog while it waits), not as tool calls
    if (block.tool_name === 'remove_children') return null
    // a task offered as a card (and the model withdrawing one) is shown as the card, not as tool calls
    if (block.tool_name === 'suggest_task' || block.tool_name === 'withdraw_task_suggestion') return null
    // T-04: the checklist shows what the model's task_list calls say, so the generic card would repeat it
    if (block.tool_name === 'task_list' && hasChecklist) return null
    if (block.tool_name === 'coordinate') {
      return <CoordinatorPhaseCard block={block} subagentCount={subagentCount} />
    }
    return (
      <>
        <ToolCallCard block={block} />
        {!hasLiveDelegations && (block.tool_name === 'delegate_to_agent' || block.tool_name === 'parallel_delegate') && <DelegationLines callId={block.tool_call_id} />}
      </>
    )
  }

  if (block.kind === 'notice') {
    return (
      <div
        className="flex items-start gap-1.5"
        style={{ fontSize: 'var(--fs-xs)', lineHeight: 1.5, color: block.tone === 'warn' ? 'var(--warn)' : 'var(--text-3)', margin: '2px 0' }}
      >
        <Info size={11} style={{ flexShrink: 0, marginTop: 3 }} />
        <span>{block.text}</span>
      </div>
    )
  }

  if (block.kind === 'subagent_activity') {
    return (
      <SubagentActivityCard block={block} />
    )
  }

  if (block.kind === 'error') {
    const errorLabels: Record<string, string> = {
      tool_call_failed: 'Tool call failed',
      invalid_tool_arguments: 'Tool call failed',
      provider_error:   'Provider error',
      timeout:          'Request timeout',
      unknown:          'Error',
      // Section 95 — a send/resend that never reached the server at all
      // (connection refused, DNS failure, timeout before any reply) vs. one
      // the server did respond to, just with something other than 403/424.
      network:      'Could not reach the server',
      send_failed:  'Message not sent',
      // TR-07 — an old conversation can be read but not continued
      legacy_conversation: 'This conversation can be read but not continued',
    }
    const isLegacy = block.errorType === 'legacy_conversation'
    const label = errorLabels[block.errorType] ?? 'Error'
    const firstLine = block.message.split('\n')[0]
    const summary = (
      <span className="flex items-center gap-1.5">
        <AlertTriangle size={11} style={{ color: 'var(--bad)', flexShrink: 0 }} />
        <span style={{ color: 'var(--bad)' }}>{label}</span>
        {!isLegacy && <span style={{ color: 'var(--text-3)' }}>· {firstLine}</span>}
        {block.provider && <span style={{ color: 'var(--text-3)', fontFamily: 'var(--font-mono)' }}>({block.provider})</span>}
      </span>
    )
    return (
      <div className="flex items-center gap-2">
        <div style={{ flex: 1, minWidth: 0 }}>
          <InlineDisclosure summary={summary} tone="danger">
            <p className="text-xs leading-relaxed" style={{ color: 'var(--text-2)', margin: 0 }}>
              {block.message}
            </p>
          </InlineDisclosure>
        </div>
        {isLegacy && (
          <button
            onClick={() => useChatStore.getState().startNewConversation()}
            className="flex items-center gap-1 px-2 py-1 rounded-lg text-xs font-medium transition-colors duration-150 flex-shrink-0"
            style={{
              background: 'color-mix(in srgb, var(--accent) 8%, transparent)',
              border: '1px solid color-mix(in srgb, var(--accent) 30%, transparent)',
              color: 'var(--accent)',
            }}
          >
            <Plus size={10} />
            Start a new conversation
          </button>
        )}
        {onRetry && !isLegacy && !block.historic && (
          <RetryControl onRetry={onRetry} turnId={retryTurnId ?? null} conversationId={conversationId ?? null} />
        )}
      </div>
    )
  }

  return null
}
