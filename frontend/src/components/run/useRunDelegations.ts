import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { delegationsApi } from '@/api/delegations'
import { formatDuration } from '@/lib/duration'
import { delegatingCallId, laneKey } from '@/lib/delegation'
import { useChatStore, type SubagentActivityBlock, type ChatMessageUI } from '@/store/chatStore'
import type { DelegationRowApi } from '@/types/api'

export type DelegationStatus = 'running' | 'completed' | 'failed' | 'cancelled' | 'interrupted' | 'unknown'
export const STATUS_WORD: Record<DelegationStatus, string> = { running: 'running', completed: 'done', failed: 'failed', cancelled: 'stopped', interrupted: 'interrupted', unknown: 'unknown' }
/** A status the backend adds later reads as "ended" (it said so: treat an unknown status as ended). */
export const statusWord = (s: string): string => (STATUS_WORD as Record<string, string>)[s] ?? 'ended'

type Tone = 'ok' | 'bad' | 'accent' | 'warn'
const TONE: Record<DelegationStatus, Tone> = { running: 'accent', completed: 'ok', failed: 'bad', cancelled: 'warn', interrupted: 'warn', unknown: 'warn' }
export const statusTone = (s: string): Tone => (TONE as Record<string, Tone>)[s] ?? 'warn'

/** One delegation: what the stream said (live) merged with what the record kept (stored). */
export interface DelegationRow {
  key: string                       // laneKey(agent_name, parent_call_id)
  agentName: string
  parentCallId: string | null
  parentDelegation: string | null
  depth: number                     // 1 = started by the main agent
  model?: string | null
  provider?: string | null
  description?: string | null
  status: DelegationStatus
  durationMs?: number | null
  tokens?: { prompt: number; completion: number } | null
  startedAt?: number | null         // epoch seconds
  laneId?: string | null            // the record's id of this delegation: asks for its thread, and stops it (null: it cannot be stopped)
  executionId?: string | null
  background?: boolean
  currentTool?: string | null       // the tool a running delegation is in
  finalText?: string | null
  stopReason?: string | null        // what the user said when stopping it
  block?: SubagentActivityBlock     // the live block, while the stream has one
}

export function summaryLine(r: DelegationRow): string {
  return [r.model, r.durationMs != null && r.status !== 'running' ? formatDuration(r.durationMs) : null].filter(Boolean).join(' · ')
}

/** A running delegation with a lane id can be stopped on its own. */
export const canStop = (r: DelegationRow): boolean => r.status === 'running' && !!r.laneId

const DELEGATING_TOOLS = new Set(['delegate_to_agent', 'parallel_delegate', 'coordinate'])
const latestAssistant = (messages: ChatMessageUI[]): ChatMessageUI | undefined => {
  for (let i = messages.length - 1; i >= 0; i--) if (messages[i].role === 'assistant') return messages[i]
  return undefined
}

function fromBlock(b: SubagentActivityBlock): DelegationRow {
  const lastTool = [...b.events].reverse().find(e => e.event === 'tool_call')?.toolName ?? null
  return {
    key: b.key, agentName: b.agentName, parentCallId: b.parentCallId ?? null, parentDelegation: b.parentDelegation ?? null, depth: b.depth ?? 1,
    model: b.model, provider: b.provider, description: b.description, status: b.status, durationMs: b.durationMs ?? (b.endedAt ? b.endedAt - b.startedAt : null),
    tokens: b.tokens ?? null, startedAt: b.startedAt / 1000, laneId: b.laneId ?? null, executionId: b.executionId ?? null, background: b.background,
    currentTool: b.status === 'running' ? lastTool : null, stopReason: b.stopReason ?? null, block: b,
  }
}

function fromStored(r: DelegationRowApi): DelegationRow {
  return {
    key: laneKey(r.agent_name, r.parent_call_id), agentName: r.agent_name, parentCallId: r.parent_call_id ?? null, parentDelegation: r.parent_delegation ?? null,
    depth: r.depth ?? 1, model: r.model, provider: r.provider, description: r.description, status: r.status, durationMs: r.duration_ms ?? null,
    tokens: r.tokens ?? null, startedAt: r.started_at ?? null, laneId: r.lane_id, executionId: r.execution_id ?? null, background: r.background ?? undefined,
    currentTool: r.current_tool ?? null, finalText: r.final_text ?? null, stopReason: r.stop_reason ?? null,
  }
}

/** The stream is the truth while a delegation runs; afterwards (and for a background one the record says has ended) the record has the fuller numbers. */
function merge(live: DelegationRow, stored: DelegationRow | undefined): DelegationRow {
  if (!stored) return live
  const stopReason = stored.stopReason ?? live.stopReason
  if (live.status === 'running' && !(live.background && stored.status !== 'running' && stored.status !== 'unknown')) {
    return { ...stored, ...live, stopReason, laneId: live.laneId ?? stored.laneId, currentTool: live.currentTool ?? stored.currentTool, executionId: live.executionId ?? stored.executionId }
  }
  return { ...stored, stopReason, block: live.block, status: stored.status === 'unknown' ? live.status : stored.status }
}

/** Keep the previous answer on screen only for the same conversation: another chat's delegations must never show in this one. */
const sameChat = (conversationId: string | null) => <T,>(previous: T | undefined, query: { queryKey: readonly unknown[] } | undefined): T | undefined =>
  (conversationId && query?.queryKey[1] === conversationId ? previous : undefined)

/**
 * The record's delegations of the open conversation, newest page first (all runs). Asked once a conversation shows a delegating tool call, again when a run
 * starts or ends, and for older pages on request. A page is the newest 50 (the backend's advice: a cold read costs about 30 ms per delegation); `total` is every delegation of the chat.
 */
export function useStoredDelegations(): { stored: DelegationRow[]; total: number | null; hasMore: boolean; fetchMore: () => void; fetchingMore: boolean; loading: boolean } {
  const conversationId = useChatStore(s => s.activeConversationId)
  const messages = useChatStore(s => s.messages)
  const running = useChatStore(s => s.isStreaming)
  const anyDelegation = messages.some(m => m.blocks.some(b => (b.kind === 'tool_call' && DELEGATING_TOOLS.has(b.tool_name)) || b.kind === 'subagent_activity'))
  const q = useInfiniteQuery({
    queryKey: ['delegations', conversationId, running],
    queryFn: ({ pageParam }) => delegationsApi.list(conversationId!, { limit: 50, before: pageParam }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: last => last.next_before ?? undefined,
    enabled: !!conversationId && anyDelegation && !running,
    staleTime: 0,
    placeholderData: sameChat(conversationId),     // while a run streams the list is not asked: keep what it showed instead of going blank (a finished background delegation would look running)
  })
  const pages = q.data?.pages ?? []
  return {
    stored: pages.flatMap(p => p.delegations).map(fromStored),
    total: pages[0]?.total ?? null,
    hasMore: !!q.hasNextPage,
    fetchMore: () => { void q.fetchNextPage() },
    fetchingMore: q.isFetchingNextPage,
    loading: q.isLoading,
  }
}

/** The delegations that are running now (cheap to ask: it reads no delegation files). Polled every few seconds while any is running. */
function useActiveDelegations(): DelegationRow[] {
  const conversationId = useChatStore(s => s.activeConversationId)
  const messages = useChatStore(s => s.messages)
  const running = useChatStore(s => s.isStreaming)
  const anyDelegation = messages.some(m => m.blocks.some(b => (b.kind === 'tool_call' && DELEGATING_TOOLS.has(b.tool_name)) || b.kind === 'subagent_activity'))
  const { data } = useQuery({
    queryKey: ['delegations-active', conversationId, running],
    queryFn: () => delegationsApi.list(conversationId!, { status: 'running', limit: 200 }),
    enabled: !!conversationId && anyDelegation && !running,
    refetchInterval: query => ((query.state.data?.delegations.length ?? 0) > 0 ? 3000 : false),
    staleTime: 0,
    placeholderData: sameChat(conversationId),
  })
  return (data?.delegations ?? []).map(fromStored)
}

export interface RunDelegations {
  /** Running now, anywhere in the chat (a background delegation outlives its run). */
  active: DelegationRow[]
  /** Finished delegations of the latest run, in the order they started. */
  thisRun: DelegationRow[]
  /** Finished delegations of earlier runs, newest first. */
  earlier: DelegationRow[]
  /** Every delegation we know of (for opening a thread). */
  all: DelegationRow[]
  /** How many delegations the chat has (the record's count), if known. */
  total: number | null
  hasMore: boolean
  fetchMore: () => void
  fetchingMore: boolean
  loading: boolean
  message: ChatMessageUI | undefined
}

/**
 * The delegations of the open chat, in three groups: running now, finished in the latest run, and finished earlier. Live they come from the stream (the
 * messages' subagent blocks); after a run, or after a reload, from the record. A stored delegation belongs to the latest run when the tool call that delegated
 * (the part of `parent_call_id` before `#`) is one of that run's tool calls; a live block and its stored row are merged by key.
 */
export function useRunDelegations(): RunDelegations {
  const messages = useChatStore(s => s.messages)
  const message = latestAssistant(messages)
  const { stored, total, hasMore, fetchMore, fetchingMore, loading } = useStoredDelegations()
  const activeStored = useActiveDelegations()

  const callIds = new Set<string>()
  for (const b of message?.blocks ?? []) if (b.kind === 'tool_call' && DELEGATING_TOOLS.has(b.tool_name)) callIds.add(b.tool_call_id)

  const byKey = new Map<string, DelegationRow>()
  for (const r of stored) byKey.set(r.key, r)
  for (const r of activeStored) byKey.set(r.key, { ...byKey.get(r.key), ...r })     // the running list is fresher than the paged one
  const latestKeys = new Set<string>()
  for (const m of messages) {
    for (const b of m.blocks) {
      if (b.kind !== 'subagent_activity') continue
      byKey.set(b.key, merge(fromBlock(b), byKey.get(b.key)))
      if (m === message) latestKeys.add(b.key)
    }
  }

  const all = [...byKey.values()]
  const isLatest = (r: DelegationRow) => latestKeys.has(r.key) || (!!delegatingCallId(r.parentCallId) && callIds.has(delegatingCallId(r.parentCallId)!))
  const started = (r: DelegationRow) => r.startedAt ?? 0
  const active = all.filter(r => r.status === 'running').sort((a, b) => started(a) - started(b))
  const done = all.filter(r => r.status !== 'running')
  const thisRun = done.filter(isLatest).sort((a, b) => started(a) - started(b))
  const earlier = done.filter(r => !isLatest(r)).sort((a, b) => started(b) - started(a))
  return { active, thisRun, earlier, all, total, hasMore, fetchMore, fetchingMore, loading, message }
}
