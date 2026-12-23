import { create } from 'zustand'
import { serverTime } from '@/lib/serverTime'
import { peerMessageOf, type PeerMessage } from '@/lib/peerMessage'
import type {
  SSEApprovalRequired, SSEPlanApprovalRequired, SSEToolCall,
  SSEToolResult, SSEUsage, PlanApprovalPlan, SSEStepLimitReached, Message,
  SSEStepProgress, PlanStepMeta, TaskItem, GoalCriterion, GoalVerdict, AskQuestion, QuestionAnswers, QuestionOutcome, RemovalOutcome, RemovalPlan, RemovalResults } from '@/types/api'
import { laneKey } from '@/lib/delegation'
import { closeItems, MAIN_AGENT } from '@/lib/tasks'

// A rendered message block (built from SSE events)
export type MessageRole = 'user' | 'assistant'

export interface ToolCallBlock {
  kind: 'tool_call'
  tool_call_id: string
  tool_name: string
  tool_input: Record<string, unknown>
  result?: unknown
  is_error?: boolean
  collapsed: boolean
  /** when the call arrived on the stream (not known for a turn read back from history): the live line's clock */
  at?: number
}

export interface ReasoningBlock {
  kind: 'reasoning'
  content: string
  collapsed: boolean
  /** when it began (live only) */
  at?: number
}

export interface TextBlock {
  kind: 'text'
  content: string
}

export interface ErrorBlock {
  kind: 'error'
  message: string
  errorType: string
  provider?: string
  historic?: boolean   // read back from history: an old failure is not retried from here
}

// A quiet one-line note in the flow of a turn: an approval decision, or a row type this version does not know.
export interface NoticeBlock {
  kind: 'notice'
  text: string
  tone: 'neutral' | 'warn'
}

// G-003 — single event emitted during a subagent delegation
export interface SubagentEvent {
  event: 'started' | 'text' | 'tool_call' | 'completed' | 'failed'
  content: string
  toolName: string | null
  ts: number
}

// G-003 — inline activity block for a single delegate_to_agent call
export interface SubagentActivityBlock {
  kind: 'subagent_activity'
  agentName: string
  /** laneKey(agent, parent_call_id): one delegation. Every store call below addresses a delegation by this key, never by the agent's name alone. */
  key: string
  parentCallId?: string | null
  parentDelegation?: string | null
  depth?: number
  provider?: string | null
  model?: string | null
  description?: string | null
  /** The id the stop call and the record's rows use (null: no stored record, it cannot be stopped). */
  laneId?: string | null
  /** It may outlive the run's stream: it is not closed when the stream ends; its end arrives on the event stream. */
  background?: boolean
  executionId?: string | null
  /** 'cancelled' = the run ended (cancelled, failed or lost) while this delegation was still open. */
  status: 'running' | 'completed' | 'failed' | 'cancelled'
  events: SubagentEvent[]
  startedAt: number
  endedAt?: number
  durationMs?: number
  tokens?: { prompt: number; completion: number }
  /** What the user said when stopping it (the stream does not send it back). */
  stopReason?: string
  collapsed: boolean   // collapses automatically on completion
}

/** What a `started` frame says about a delegation. */
export interface SubagentStart {
  agentName: string; key: string; ts: number
  parentCallId?: string | null; parentDelegation?: string | null; depth?: number
  provider?: string | null; model?: string | null; description?: string | null
  laneId?: string | null; background?: boolean; executionId?: string | null
}
/** What a `completed` / `failed` frame adds. */
export interface SubagentEnd { durationMs?: number; tokens?: { prompt: number; completion: number }; provider?: string | null; model?: string | null }

// V6.14 — one row per PEV step, built live from step_progress SSE events keyed
// by step_index. Self-corrects after a replan: a later 'running' event for the
// same index simply overwrites the title/status, no array-splicing needed.
export interface PlanTraceStepRow {
  index:                 number
  title:                 string
  status:                'running' | 'verifying' | 'completed' | 'failed' | 'replanning' | 'replan_skipped' | 'cancelled' | 'skipped'
  verificationSummary?:  string
  verificationIssues?:   string
  replanReason?:         string
  errorDetail?:          string
  replaced?:             boolean   // history only: the step failed and a replan replaced it (status stays 'failed')
}

export interface PlanTraceBlock {
  kind:        'plan_trace'
  goal:        string
  totalSteps:  number                // may grow after a replan — always taken from the latest event
  planSteps?:  PlanStepMeta[]        // the *initial* plan snapshot, for context — not kept in sync after a replan
  steps:       PlanTraceStepRow[]    // ordered by index, current live state
  complete?:   { stepsCompleted: number; stepsFailed: number; stepsSkipped: number; replanCount: number }
  cancelled?:  boolean
  // A-20: whether the finished plan met its goal. The criteria come only with the stored plan row (a reload).
  goalCheck?:  { verdict: GoalVerdict; message?: string; criteria?: GoalCriterion[] }
}

// TR-08: "Summary from here". The backend marks where a summary starts with a `summary` row placed just before the
// message it starts at. The messages stay in the list; the model reads the summary instead of them.
export interface SummaryBlock {
  kind: 'summary'
  text: string
  fromMessageId?: string
  covered?: number     // how many messages it covers
}

// UX-03: a question the model asked in the middle of a run. It waits in the flow of the turn (where the `ask_user` call was) and
// stays there afterwards as a summary of the answers. The model's own `ask_user` call and result are not shown.
export interface QuestionBlock {
  kind: 'question'
  /** null on a row read back from history (nothing waits then) */
  token: string | null
  executionId: string | null
  questions: AskQuestion[]
  status: 'waiting' | QuestionOutcome
  answers?: QuestionAnswers
  /** question texts the user skipped one by one */
  skipped?: string[]
  response?: string
  /** epoch seconds: when a question nobody answers is let go (the run then goes on by itself) */
  expiresAt?: number | null
}

// A task the model offered as a card, in the turn where it offered it. What became of it (open, started, dismissed ...) is the card's own
// state on the server (`SuggestionCard` reads it), so this only says which card it is.
export interface SuggestionBlock {
  kind: 'suggestion'
  suggestionId: string
  title: string
  description: string
}

// P-29: the model asks to remove child chats once their work is in. It waits in the turn like a question (the dialog shows the open one) and
// stays there afterwards as a record of what was removed. The model's own `remove_children` call and result are not shown.
export interface RemovalBlock {
  kind: 'removal'
  /** null on a row read back from history (nothing waits then) */
  token: string | null
  executionId: string | null
  plan: RemovalPlan | null
  status: 'waiting' | RemovalOutcome
  results?: RemovalResults | null
  /** a history row's own line ("Removed 2 chats and 1 daemon") */
  content?: string | null
  expiresAt?: number | null
}

// P-30: a message from the parent chat, a child chat or a background helper. A message that woke the chat is the first item of its turn
// (a `user` item holding only this block: never the user's own bubble); one taken in while a run was going sits inside that run's turn.
export interface PeerMessageBlock extends PeerMessage {
  kind: 'peer_message'
  /** the history row's id (also what keeps a live copy from being added twice) */
  id: string
}

export type ContentBlock = TextBlock | ReasoningBlock | ToolCallBlock | ErrorBlock | NoticeBlock | SubagentActivityBlock | PlanTraceBlock | SummaryBlock | QuestionBlock | SuggestionBlock | RemovalBlock | PeerMessageBlock

/** The removal request that waits for an answer now, if any (the last one). */
export function openRemoval(messages: { blocks: ContentBlock[] }[]): RemovalBlock | null {
  for (let i = messages.length - 1; i >= 0; i--) {
    const bs = messages[i].blocks
    for (let j = bs.length - 1; j >= 0; j--) { const b = bs[j]; if (b.kind === 'removal' && b.status === 'waiting') return b }
  }
  return null
}

/** The question that waits for an answer now, if any (the last one). */
export function openQuestion(messages: { blocks: ContentBlock[] }[]): QuestionBlock | null {
  for (let i = messages.length - 1; i >= 0; i--) {
    const bs = messages[i].blocks
    for (let j = bs.length - 1; j >= 0; j--) { const b = bs[j]; if (b.kind === 'question' && b.status === 'waiting') return b }
  }
  return null
}

// A message that is only the summary marker (it is its own list item, between two turns)
/** P-30: a turn that a message from the parent, a child or a helper started (not the user's own message). */
export const isPeerMessage = (m: { role: MessageRole; blocks: ContentBlock[] } | undefined): boolean =>
  !!m && m.role === 'user' && m.blocks.length > 0 && m.blocks.every(b => b.kind === 'peer_message')

export const isSummaryMessage = (m: { blocks: ContentBlock[] } | undefined): boolean =>
  !!m && m.blocks.length === 1 && m.blocks[0].kind === 'summary'

/** One checklist of a run, kept on the message that made it (it belongs to the run, a new message starts clean). */
export interface TaskListUI {
  key: string                       // laneKey(agent, parent_call_id)
  agent: string
  parentCallId: string | null
  source: 'tool' | 'plan'
  final: boolean
  items: TaskItem[]
}

export interface ChatMessageUI {
  id: string
  role: MessageRole
  blocks: ContentBlock[]
  /** The run's checklists by laneKey: the main agent's, the plan's, and each subagent's. Not drawn in the message: the Run panel shows them. */
  tasks?: Record<string, TaskListUI>
  usage?: SSEUsage
  createdAt: Date
  // History only. Tool results whose call is not in this message (the page boundary of a long round fell
  // between them). mergeAssistantMessages() pairs them up when the older page arrives.
  orphanResults?: ToolResultRow[]
}

export interface ToolResultRow {
  tool_call_id?: string
  result: unknown
  is_error: boolean
}

// Approval gate state machine
export type ApprovalState =
  | { status: 'idle' }
  /** `inline`: a question of the chat on screen, shown as a card in the conversation; otherwise a dialog (a daemon or helper) */
  | { status: 'tool'; event: SSEApprovalRequired; inline?: boolean }
  | { status: 'plan'; event: SSEPlanApprovalRequired; plan: PlanApprovalPlan }

// Step-limit extension gate — non-modal, distinct from ApprovalState (which
// blocks the whole viewport); this is a dismissible banner alongside the chat.
export type StepLimitGateState =
  | { status: 'idle' }
  | { status: 'active'; event: SSEStepLimitReached }

// ── Viewport mode ────────────────────────────────────────────────────────────
// 'conversation' = normal chat; 'daemon' / 'agent' = execution viewer
// remaining values = panel-browse placeholders (no chat input)
export type ViewMode =
  | 'conversation'
  | 'daemon'
  | 'agent'
  | 'agents'      // browse / manage subagents (full main-view panel)
  | 'daemons'     // browse / manage daemons (full main-view panel)
  | 'memory'
  | 'rag'
  | 'skills'
  | 'projects'
  | 'settings'
  | 'analytics'
  | 'mcp'
  | 'hooks'
  | 'docs'
  | 'library'     // the file library (DB-05)
  | 'scripts'     // the saved scripts of script-mode daemons (P-05a)
  | 'storage'     // storage and cleanup (H-01, P-21)
  | 'welcome'

export interface ViewTarget {
  type: 'daemon' | 'agent'
  name: string
  executionId: string | null
  systemPrompt?: string   // agent: pre-fills system prompt when user sends
  model?: string
  provider?: string
}

export interface ChatState {
  // Active conversation
  activeConversationId: string | null
  activeExecutionId: string | null

  // Viewport mode — which content the main chat area shows
  viewMode: ViewMode
  activeViewTarget: ViewTarget | null
  replayLoading: boolean   // true while waiting for execution replay SSE to open

  // Messages in the active conversation
  messages: ChatMessageUI[]

  // Pagination state (B-013)
  hasMoreMessages: boolean
  nextMessageCursor: string | null

  // Section 95 — set when the initial message fetch for the active
  // conversation fails, so ChatView.tsx can tell "genuinely empty/new chat"
  // (EmptyState) apart from "a real conversation whose messages didn't load"
  // (activeConversationId is set, but this is too). Cleared by
  // clearMessages()/loadMessages() — i.e. by any subsequent select or a
  // successful load.
  messagesLoadError: string | null
  setMessagesLoadError: (msg: string | null) => void

  // Streaming state
  isStreaming: boolean
  stopRequested: boolean   // true from the moment Stop is clicked until the backend
                            // actually confirms termination (done/cancelled) — see setStreaming
  streamingMsgId: string | null   // id of the message being built
  /** P-30: messages the run took in before its message was on screen (the feed can be quicker than the stream's first frame) */
  pendingPeer: PeerMessageBlock[]
  workerDown: boolean         // true if SSE timed out
  executionStartedAt: number | null   // Date.now() when streaming starts (for elapsed timer)
  attachedExecutionId: string | null  // a run this window re-attached to: its stream replays from the start
  attachedStartedAt: number | null
  /** Follow a run that is already going: drop the half-written rows of its turn (the replay rebuilds them). */
  reattach: (executionId: string, startedAt: number | null) => void
  /** A stopped run: a plan that never completed reads as cancelled. */
  closePlan: (msgId: string) => void
  /** UX-03: a question arrived (a replay of one already shown replaces it) */
  addQuestion: (msgId: string, block: QuestionBlock) => void
  /** a task card was offered in this turn (a replay of one already shown is ignored) */
  addSuggestion: (msgId: string, block: SuggestionBlock) => void
  /** UX-03: the question with this token was answered, skipped, timed out or cancelled */
  resolveQuestion: (token: string, outcome: QuestionOutcome, answers?: QuestionAnswers | null, skipped?: string[] | null) => void
  /** The run is over (stopped, or ended some other way): a question it still had on screen can no longer be answered. */
  closeQuestions: (executionId: string) => void
  addRemoval: (msgId: string, block: RemovalBlock) => void
  /** P-30: a message on the run's stream (`message_received`), added to its turn once (a woken turn's first message is already there) */
  addPeerMessages: (blocks: PeerMessageBlock[]) => void
  resolveRemoval: (token: string, outcome: RemovalOutcome, results?: RemovalResults | null) => void
  stepProgress: {                      // PEV only — updated by step_progress SSE events
    step_index: number
    total_steps: number
    step_title: string
    step_status: string
  } | null
  statusMessage: string | null         // transient status (e.g. "Summarising conversation…")
  providerFallbackNotice: { provider: string; model: string } | null   // cleared at turn start
  // Section 102 - provider.fallback_promoted arrives on the user-event channel, usually
  // BEFORE the assistant message starts, so it is keyed by execution id (shown only when
  // it matches activeExecutionId) rather than cleared at turn start like the notice above.
  providerPromotion: { executionId: string; summary: string } | null

  // Approval gate
  approval: ApprovalState

  // Step-limit extension gate (V6.13) — non-modal banner, separate from approval
  stepLimitGate: StepLimitGateState

  // Welcome screen / What's New overlay — driven by Electron IPC signals
  forceWelcome: boolean         // app-installed: bypass localStorage gate
  showWhatsNew: boolean         // app-updated: show What's New modal
  whatsNewVersion: string | null
  setForceWelcome: () => void
  clearForceWelcome: () => void
  setShowWhatsNew: (version: string) => void
  dismissWhatsNew: () => void

  // Actions
  setActiveConversation: (conversationId: string | null) => void
  setActiveExecution: (executionId: string | null) => void
  setViewDaemon: (name: string, executionId: string | null) => void
  setViewAgent: (name: string, opts?: { systemPrompt?: string; model?: string; provider?: string }) => void
  setViewWelcome: () => void
  setViewConversation: () => void
  setActiveConvInPlace: (id: string) => void   // sets activeConversationId without changing viewMode
  setViewMemory: () => void
  setViewRAG: () => void

  // Memory panel shared UI state
  memoryTab: 'user' | 'agent'
  memoryFilter: string
  memoryAdding: boolean
  memoryScope: string
  setMemoryTab: (tab: 'user' | 'agent') => void
  setMemoryFilter: (cat: string) => void
  setMemoryAdding: (v: boolean) => void
  setMemoryScope: (scope: string) => void
  setViewSkills: () => void
  setViewSkillDetail: (name: string) => void
  setViewSkillFile: (filePath: string) => void
  skillBrowseId: string | null
  skillFilePath: string | null
  setViewAgents: () => void
  setViewAgentDetail: (name: string) => void   // '__new__' = create form, else agent name = edit form
  agentBrowseId: string | null
  setViewDaemons: () => void
  setViewDaemonDetail: (name: string) => void   // '__new__' = create form, else daemon name = edit form
  daemonBrowseId: string | null
  setViewProjects: () => void
  setViewProject: (id: string) => void   // open a specific project in the chat area; '__new__' = create form
  setViewSettings: () => void
  setViewAnalytics: () => void
  setViewMCP: () => void
  setViewMCPEdit: (id: string, returnProjectId?: string) => void   // navigate to MCP panel and pre-open edit form for this config id
  clearMCPBrowse: () => void             // clear mcpBrowseId after edit form is opened
  mcpBrowseId: string | null
  mcpReturnProjectId: string | null          // if set, closeForm returns to this project's MCP tab
  setViewHooks: () => void
  setViewDocs: (path?: string) => void
  setViewLibrary: () => void
  setViewScripts: () => void
  setViewStorage: () => void
  docsPath: string

  // Embedded preview pane (CDP-driven browser automation) — a persistent
  // side panel, not a ViewMode: it coexists with whatever's currently
  // showing (chat or any full-view panel) rather than replacing it, so it's
  // deliberately NOT reset by VIEW_RESET/any setView* action. Global (not
  // AppShell-local useState) because ToolCallCard's screenshot thumbnails
  // need to open it from deep inside the message tree.
  previewOpen: boolean
  setPreviewOpen: (open: boolean) => void

  // Project browse shared UI state
  projectBrowseId: string | null   // '__new__' = create form, else project id = browse/overview
  projectBrowseTab: string           // 'overview' | 'conversations' | 'files' | 'agents' | 'daemons' | 'tasks' | 'knowledge' | 'policies' | 'errors'
  projectConvId: string | null    // conversation open inside project view (keeps viewMode:'projects')
  projectConvTitle: string | null    // title of the open conversation
  projectKnowledgeUpload: boolean             // signal: (+) button clicked — trigger file dialog
  setProjectBrowseTab: (tab: string) => void
  setProjectConvId: (id: string | null, title?: string | null) => void
  setProjectKnowledgeUpload: (v: boolean) => void
  setReplayLoading: (v: boolean) => void
  addUserMessage: (content: string) => string
  setMessageId: (localId: string, serverId: string) => void   // the backend's id for a message added locally
  startAssistantMessage: () => string
  appendTextChunk: (msgId: string, chunk: string) => void
  appendReasoningChunk: (msgId: string, chunk: string) => void
  addToolCall: (msgId: string, event: SSEToolCall) => void
  resolveToolCall: (msgId: string, event: SSEToolResult) => void
  finalizeMessage: (msgId: string, usage?: SSEUsage) => void
  attachUsage: (msgId: string, usage: SSEUsage) => void
  addStreamError: (message: string, errorType: string, provider?: string) => void
  appendErrorBlock: (msgId: string, message: string, errorType: string, provider?: string) => void
  setStreaming: (v: boolean) => void
  setStopRequested: (v: boolean) => void
  setWorkerDown: (v: boolean) => void
  setApproval: (state: ApprovalState) => void
  clearApproval: () => void
  setStepLimitGate: (state: StepLimitGateState) => void
  clearStepLimitGate: () => void
  setStepProgress: (p: ChatState['stepProgress']) => void
  applyStepProgress: (msgId: string, event: SSEStepProgress) => void
  setStatusMessage: (msg: string | null) => void
  setProviderFallbackNotice: (notice: { provider: string; model: string } | null) => void
  setProviderPromotion: (p: { executionId: string; summary: string } | null) => void
  toggleReasoning: (msgId: string, blockIdx: number) => void
  startSubagentDelegation: (msgId: string, start: SubagentStart) => void
  appendSubagentEvent: (msgId: string, key: string, event: SubagentEvent) => void
  finalizeSubagentDelegation: (msgId: string, key: string, status: 'completed' | 'failed' | 'cancelled', ts: number, end?: SubagentEnd) => void
  noteStopReason: (key: string, reason: string) => void
  /** The run ended: close every delegation of the message that is still open (nothing else will). */
  closeOpenSubagents: (msgId: string, ts: number) => void
  /** T-04: a list always arrives whole: it replaces the one with the same key. */
  applyTasks: (msgId: string, list: TaskListUI) => void
  /** The run ended: whatever is still open in its lists is "not finished" (covers a run that ended without a final event). */
  closeOpenTasks: (msgId: string) => void
  toggleSubagent: (msgId: string, key: string) => void
  truncateMessagesFrom: (msgId: string) => void
  startNewConversation: () => void
  clearMessages: () => void
  loadMessages: (msgs: ChatMessageUI[], hasMore?: boolean, cursor?: string | null) => void
  prependMessages: (older: ChatMessageUI[], hasMore: boolean, cursor: string | null) => void
}

const uuid = () => crypto.randomUUID()

// ── Convert a persisted API Message → ChatMessageUI ───────────────────────────
function tryParseJSON(s: string | null): Record<string, unknown> {
  if (!s) return {}
  try { return JSON.parse(s) as Record<string, unknown> } catch { return {} }
}

// Row types that are the conversation's words. `tool_call` / `tool_result` are tool work; `plan`, `approval`
// and `error` are notices the backend adds to a turn (TR-07). Any other type is one this version does not
// know: its one-line `content` is shown as a quiet notice so a later type never breaks or hides a turn.
const isTextRow = (t: Message['type']) => t == null || t === 'text' || t === 'attachment_context'
const rowHasArgs = (row: Message): boolean => row.tool_args != null && typeof row.tool_args === 'object'

const str = (v: unknown): string | undefined => (typeof v === 'string' && v !== '' ? v : undefined)
const numOr = (v: unknown, d: number): number => (typeof v === 'number' && Number.isFinite(v) ? v : d)

const STEP_STATUSES: readonly PlanTraceStepRow['status'][] =
  ['running', 'verifying', 'completed', 'failed', 'replanning', 'replan_skipped', 'cancelled', 'skipped']

// The plan row's `detail` → the block the live view builds from step_progress events. A step that never ran
// (no final status) has no row, as live; the plan's own list of steps is kept for context.
function planBlockFromDetail(d: Record<string, unknown>): PlanTraceBlock {
  const steps = Array.isArray(d.steps) ? d.steps.filter((s): s is Record<string, unknown> => !!s && typeof s === 'object') : []
  const rows: PlanTraceStepRow[] = steps
    .filter(s => STEP_STATUSES.includes(s.status as PlanTraceStepRow['status']))
    .map(s => ({
      index:  numOr(s.index, 0),
      title:  str(s.title) ?? `Step ${numOr(s.index, 0) + 1}`,
      status: s.status as PlanTraceStepRow['status'],
      verificationSummary: str(s.verification_notes) ?? str(s.result_summary),
      ...(s.replaced === true ? { replaced: true } : {}),
    }))
  const block: PlanTraceBlock = {
    kind: 'plan_trace',
    goal: str(d.goal) ?? '',
    totalSteps: numOr(d.steps_total, steps.length),
    planSteps: steps.map(s => ({
      index: numOr(s.index, 0), title: str(s.title) ?? '', description: str(s.description) ?? '',
      tool_hint: str(s.tool_hint) ?? null,
    })),
    steps: rows,
  }
  if (d.status === 'cancelled') block.cancelled = true
  else block.complete = {
    stepsCompleted: numOr(d.steps_completed, rows.filter(r => r.status === 'completed').length),
    // The backend counts failures that nothing replaced (`steps_failed`) and skipped steps (`steps_skipped`),
    // the same figures the live summary shows. A plan row written before those fields existed has neither:
    // a step that failed and was replanned keeps its 'failed' status, so counting from the steps would call a
    // completed plan failed. For such a row only a plan that did not complete reports its failed steps.
    stepsFailed:    numOr(d.steps_failed, d.status === 'completed' ? 0 : rows.filter(r => r.status === 'failed').length),
    stepsSkipped:   numOr(d.steps_skipped, rows.filter(r => r.status === 'skipped').length),
    replanCount:    numOr(d.replans, 0),
  }
  const verdict = d.goal_verdict
  if (verdict === 'success' || verdict === 'pending' || verdict === 'not_successful') {
    const criteria = Array.isArray(d.goal_criteria_results)
      ? d.goal_criteria_results.filter((c): c is Record<string, unknown> => !!c && typeof c === 'object')
          .map(c => ({ criterion: str(c.criterion) ?? '', met: typeof c.met === 'boolean' ? c.met : null, evidence: str(c.evidence) }))
          .filter(c => c.criterion)
      : []
    block.goalCheck = { verdict, message: str(d.goal_verification_message), ...(criteria.length ? { criteria } : {}) }
  }
  return block
}

// History → the same shape the live stream builds. The backend returns one row per message, oldest first: a
// user row, then for each model call the narration + its tool calls (`tool_call` rows; the narration is the
// `content` of the first row only), then one `tool_result` row per call, and finally the answer. A whole
// turn of assistant rows becomes ONE assistant message whose blocks run in that order, so a reload reads
// exactly like the live view did: text, tool cards, text, tool cards, answer.
export function apiMessagesToUI(rows: Message[]): ChatMessageUI[] {
  const out: ChatMessageUI[] = []
  let cur: ChatMessageUI | null = null

  const callBlocks = (m: ChatMessageUI) => m.blocks.filter((b): b is ToolCallBlock => b.kind === 'tool_call')

  for (const [i, row] of rows.entries()) {
    // The summary marker is its own item between two turns, never a part of the turn before it.
    if (row.type === 'summary') {
      cur = null
      const d = row.detail ?? {}
      out.push({
        id: row.id, role: 'assistant', createdAt: serverTime(row.created_at),
        blocks: [{
          kind: 'summary', text: str(d.summary) ?? row.content ?? '',
          fromMessageId: str(d.from_message_id),
          covered: typeof d.messages_covered === 'number' ? d.messages_covered : undefined,
        }],
      })
      continue
    }

    if (row.role === 'user' && row.type === 'message') {
      // P-30: a message from the parent, a child or a helper. `detail.how` says it: `woke` starts a turn of its own; `next_step` (a running
      // run took it in) and `next_turn` (held, then taken in at the start of the next turn) are part of that turn. Older rows have no detail:
      // after a tool result or right after the turn's first message it was taken in by a run, otherwise it woke the chat.
      const block: PeerMessageBlock = { kind: 'peer_message', id: row.id, ...peerMessageOf(row.content ?? '', row.detail) }
      const how = str(row.detail?.how)
      const prev = i > 0 ? rows[i - 1] : null
      const inRun = how ? how !== 'woke' : !!prev && (prev.role === 'tool' || prev.type === 'tool_result' || prev.role === 'user')
      if (inRun) {
        if (!cur) { cur = { id: row.id, role: 'assistant', blocks: [], createdAt: serverTime(row.created_at) }; out.push(cur) }
        cur.blocks.push(block)
      } else {
        cur = null
        out.push({ id: row.id, role: 'user', blocks: [block], createdAt: serverTime(row.created_at) })
      }
      continue
    }

    if (row.role === 'user') {
      cur = null
      if (!isTextRow(row.type)) continue
      out.push({
        id: row.id, role: 'user',
        blocks: row.content ? [{ kind: 'text', content: row.content }] : [],
        createdAt: serverTime(row.created_at),
      })
      continue
    }

    const isCall   = row.type === 'tool_call'
    const isResult = row.type === 'tool_result' || row.role === 'tool'

    if (!cur) {
      cur = { id: row.id, role: 'assistant', blocks: [], createdAt: serverTime(row.created_at) }
      out.push(cur)
    }

    // The model's reasoning comes first on its row, as live (before the narration / answer).
    if (row.reasoning && (isCall || isTextRow(row.type))) {
      cur.blocks.push({ kind: 'reasoning', content: row.reasoning, collapsed: true })
    }

    if (row.type === 'tasks') {
      // T-04: the final state of one checklist of the run (the main agent's, the plan's or a subagent's), kept on the turn it belongs to.
      const d = row.detail ?? {}
      const items = Array.isArray(d.tasks) ? (d.tasks as TaskItem[]) : []
      if (items.length > 0) {
        const agent = str(d.agent) ?? MAIN_AGENT
        const parentCallId = str(d.parent_call_id) ?? null
        const key = laneKey(agent, parentCallId)
        cur.tasks = { ...(cur.tasks ?? {}), [key]: { key, agent, parentCallId, source: d.source === 'plan' ? 'plan' : 'tool', final: true, items } }
      }
      continue
    }

    if (row.type === 'plan') {
      // Live puts the plan summary at the top of the turn; the backend writes it where the plan finished.
      if (row.detail) cur.blocks.unshift(planBlockFromDetail(row.detail))
      else if (row.content) cur.blocks.push({ kind: 'notice', text: row.content, tone: 'neutral' })
    } else if (row.type === 'approval') {
      const decision = str(row.detail?.decision)
      const refused = decision === 'denied' || decision === 'rejected' || decision === 'timed_out'
      if (row.content) cur.blocks.push({ kind: 'notice', text: row.content, tone: refused ? 'warn' : 'neutral' })
    } else if (row.type === 'suggestion') {
      // the row only says what was offered; the card's state comes from GET /task-suggestions
      const d = row.detail ?? {}
      const id = str(d.suggestion_id)
      if (id) cur.blocks.push({ kind: 'suggestion', suggestionId: id, title: str(d.title) ?? '', description: str(d.description) ?? '' })
      else if (row.content) cur.blocks.push({ kind: 'notice', text: row.content, tone: 'neutral' })
    } else if (row.type === 'question') {
      // UX-03: what the model asked and what the user answered, where the call was
      const d = row.detail ?? {}
      const outcome = str(d.outcome)
      const status = outcome === 'answered' || outcome === 'dismissed' || outcome === 'timed_out' || outcome === 'cancelled' ? outcome : 'answered'
      const questions = Array.isArray(d.questions) ? (d.questions as AskQuestion[]) : []
      const answers = d.answers && typeof d.answers === 'object' && !Array.isArray(d.answers) ? (d.answers as QuestionAnswers) : undefined
      const skipped = Array.isArray(d.skipped) ? d.skipped.filter((x): x is string => typeof x === 'string') : undefined
      if (questions.length > 0) cur.blocks.push({ kind: 'question', token: null, executionId: str(d.execution_id) ?? null, questions, status, answers, skipped, response: str(d.response) })
      else if (row.content) cur.blocks.push({ kind: 'notice', text: row.content, tone: 'neutral' })
    } else if (row.type === 'removal') {
      // P-29: the request to remove finished child chats, and what became of it ("Removed 2 chats and 1 daemon")
      const d = row.detail ?? {}
      const outcome = str(d.outcome)
      const status = outcome === 'removed' || outcome === 'declined' || outcome === 'timed_out' || outcome === 'cancelled' ? outcome : 'declined'
      const results = d.results && typeof d.results === 'object' && !Array.isArray(d.results) ? (d.results as RemovalResults) : null
      cur.blocks.push({ kind: 'removal', token: null, executionId: str(d.execution_id) ?? null, plan: null, status, results, content: row.content ?? null })
    } else if (row.type === 'error') {
      cur.blocks.push({
        kind: 'error', message: row.content ?? '', historic: true,
        errorType: str(row.detail?.error_type) ?? 'unknown', provider: str(row.detail?.provider),
      })
    } else if (!isCall && !isResult && !isTextRow(row.type)) {
      if (row.content) cur.blocks.push({ kind: 'notice', text: row.content, tone: 'neutral' })
    } else if (isCall) {
      // New rows carry the arguments in `tool_args` and the model's narration in `content`. Older rows had
      // the arguments as JSON in `content` and no narration.
      const hasArgs = rowHasArgs(row)
      if (hasArgs && row.content) cur.blocks.push({ kind: 'text', content: row.content })
      cur.blocks.push({
        kind: 'tool_call',
        tool_call_id: row.tool_call_id ?? row.id,
        tool_name: row.tool_name ?? '',
        tool_input: hasArgs ? (row.tool_args as Record<string, unknown>) : tryParseJSON(row.content),
        collapsed: true,
      })
    } else if (isResult) {
      const result: unknown = row.tool_result ?? row.content ?? ''
      const isError = row.is_error ?? false
      // Pair by the provider's call id; rows from before that id existed pair with the first call still open.
      const calls = callBlocks(cur)
      const target = row.tool_call_id
        ? calls.find(b => b.tool_call_id === row.tool_call_id)
        : calls.find(b => b.result === undefined)
      if (target) {
        target.result = result
        target.is_error = isError
        if (!target.tool_name && row.tool_name) target.tool_name = row.tool_name
      } else {
        // The call is on an older page that has not been loaded yet.
        cur.orphanResults = [...(cur.orphanResults ?? []), { tool_call_id: row.tool_call_id, result, is_error: isError }]
      }
    } else if (row.content) {
      cur.blocks.push({ kind: 'text', content: row.content })
    }
  }

  // A call with no result row (a run that was stopped) is finished, not "running…".
  for (const m of out) for (const b of callBlocks(m)) if (b.result === undefined) b.result = null
  return out
}

// Join the end of an older page onto the start of the loaded page when one assistant turn runs across the
// page boundary, pairing any tool results that arrived ahead of their call.
export function mergeAssistantMessages(older: ChatMessageUI, newer: ChatMessageUI): ChatMessageUI {
  const blocks = [...older.blocks, ...newer.blocks]
  const rest: ToolResultRow[] = []
  for (const orphan of newer.orphanResults ?? []) {
    const target = orphan.tool_call_id
      ? blocks.find((b): b is ToolCallBlock => b.kind === 'tool_call' && b.tool_call_id === orphan.tool_call_id)
      : undefined
    if (target) { target.result = orphan.result; target.is_error = orphan.is_error }
    else rest.push(orphan)
  }
  const orphanResults = [...(older.orphanResults ?? []), ...rest]
  return { ...older, blocks, orphanResults: orphanResults.length ? orphanResults : undefined }
}

const VIEW_RESET = {
  messages: [] as ChatMessageUI[],
  activeConversationId: null as string | null,
  activeExecutionId: null as string | null,
  isStreaming: false,
  stopRequested: false,
  streamingMsgId: null as string | null,
  pendingPeer: [] as PeerMessageBlock[],
  hasMoreMessages: false,
  nextMessageCursor: null as string | null,
  messagesLoadError: null as string | null,
  approval: { status: 'idle' } as ApprovalState,
  stepLimitGate: { status: 'idle' } as StepLimitGateState,
  executionStartedAt: null as number | null,
  stepProgress: null as null,
  statusMessage: null as string | null,
  providerFallbackNotice: null as { provider: string; model: string } | null,
}

export const useChatStore = create<ChatState>((set) => ({
  activeConversationId: null,
  activeExecutionId: null,
  viewMode: 'conversation',
  activeViewTarget: null,
  replayLoading: false,
  skillBrowseId: null,
  skillFilePath: null,
  agentBrowseId: null,
  daemonBrowseId: null,
  mcpBrowseId: null,
  mcpReturnProjectId: null,
  messages: [],
  hasMoreMessages: false,
  nextMessageCursor: null,
  messagesLoadError: null,
  setMessagesLoadError: (msg) => set({ messagesLoadError: msg }),
  isStreaming: false,
  stopRequested: false,
  streamingMsgId: null,
  pendingPeer: [],
  workerDown: false,
  approval: { status: 'idle' },
  stepLimitGate: { status: 'idle' },
  forceWelcome: false,
  showWhatsNew: false,
  whatsNewVersion: null,
  executionStartedAt: null,
  attachedExecutionId: null,
  attachedStartedAt: null,
  stepProgress: null,
  statusMessage: null,
  providerFallbackNotice: null,
  providerPromotion: null,

  // Switching to a conversation also exits daemon/agent viewport mode
  setActiveConversation: (id) => set({
    activeConversationId: id,
    viewMode: 'conversation',
    activeViewTarget: null,
    replayLoading: false,
  }),
  setActiveExecution: (id) => set({ activeExecutionId: id }),

  setViewDaemon: (name, executionId) => set({
    ...VIEW_RESET,
    viewMode: 'daemon',
    activeViewTarget: { type: 'daemon', name, executionId },
    replayLoading: false,   // nothing is replayed any more (the stream it used does not exist); the monitor card loads its own data
  }),

  setViewAgent: (name, opts) => set({
    ...VIEW_RESET,
    viewMode: 'agent',
    activeViewTarget: {
      type: 'agent', name, executionId: null,
      systemPrompt: opts?.systemPrompt,
      model: opts?.model,
      provider: opts?.provider,
    },
    replayLoading: false,
  }),

  setViewConversation: () => set({
    viewMode: 'conversation', activeViewTarget: null, replayLoading: false,
  }),
  setActiveConvInPlace: (id) => set({ activeConversationId: id, activeExecutionId: null }),

  memoryTab: 'user',
  memoryFilter: 'all',
  memoryAdding: false,
  memoryScope: 'default',
  setMemoryTab: (tab) => set({ memoryTab: tab }),
  setMemoryFilter: (cat) => set({ memoryFilter: cat }),
  setMemoryAdding: (v) => set({ memoryAdding: v }),
  setMemoryScope: (scope) => set({ memoryScope: scope }),

  setViewMemory: () => set({ ...VIEW_RESET, viewMode: 'memory' }),
  setViewRAG: () => set({ ...VIEW_RESET, viewMode: 'rag' }),
  setViewSkills: () => set({ ...VIEW_RESET, viewMode: 'skills', skillBrowseId: null, skillFilePath: null }),
  setViewSkillDetail: (name) => set({ skillBrowseId: name, skillFilePath: null }),
  setViewSkillFile: (filePath) => set({ skillFilePath: filePath }),
  setViewAgents: () => set({ ...VIEW_RESET, viewMode: 'agents', agentBrowseId: null }),
  setViewAgentDetail: (name) => set({ agentBrowseId: name }),
  setViewDaemons: () => set({ ...VIEW_RESET, viewMode: 'daemons', daemonBrowseId: null }),
  setViewDaemonDetail: (name) => set({ daemonBrowseId: name }),
  setViewProjects: () => set({ ...VIEW_RESET, viewMode: 'projects', projectBrowseId: null, projectConvId: null, projectConvTitle: null }),
  setViewProject: (id) => set({ ...VIEW_RESET, viewMode: 'projects', projectBrowseId: id, projectBrowseTab: 'overview', projectConvId: null, projectConvTitle: null }),
  setViewSettings: () => set({ ...VIEW_RESET, viewMode: 'settings' }),
  setViewAnalytics: () => set({ ...VIEW_RESET, viewMode: 'analytics' }),
  setViewMCP: () => set({ ...VIEW_RESET, viewMode: 'mcp', mcpBrowseId: null, mcpReturnProjectId: null }),
  setViewMCPEdit: (id, returnProjectId) => set({ ...VIEW_RESET, viewMode: 'mcp', mcpBrowseId: id, mcpReturnProjectId: returnProjectId ?? null }),
  clearMCPBrowse: () => set({ mcpBrowseId: null }),
  setViewHooks: () => set({ ...VIEW_RESET, viewMode: 'hooks' }),
  docsPath: '01-introduction/01-getting-started',
  setViewLibrary: () => set({ ...VIEW_RESET, viewMode: 'library' }),
  setViewScripts: () => set({ ...VIEW_RESET, viewMode: 'scripts' }),
  setViewStorage: () => set({ ...VIEW_RESET, viewMode: 'storage' }),
  setViewDocs: (path) => set({ ...VIEW_RESET, viewMode: 'docs', docsPath: path ?? '01-introduction/01-getting-started' }),
  setViewWelcome: () => set({ ...VIEW_RESET, viewMode: 'welcome' }),
  previewOpen: false,
  setPreviewOpen: (open) => set({ previewOpen: open }),
  setForceWelcome: () => set({ forceWelcome: true }),
  clearForceWelcome: () => set({ forceWelcome: false }),
  setShowWhatsNew: (version) => set({ showWhatsNew: true, whatsNewVersion: version }),
  dismissWhatsNew: () => set({ showWhatsNew: false, whatsNewVersion: null }),

  projectBrowseId: null,
  projectBrowseTab: 'overview',
  projectConvId: null,
  projectConvTitle: null,
  projectKnowledgeUpload: false,
  setProjectBrowseTab: (tab) => set({ projectBrowseTab: tab, projectConvId: null, projectConvTitle: null }),
  // '__new__' is an EMPTY chat: the previous one's id and messages must go with it, or the first message is added to that chat.
  setProjectConvId: (id, title) => set({ ...(id === '__new__' ? VIEW_RESET : {}), projectConvId: id, projectConvTitle: title ?? null }),
  setProjectKnowledgeUpload: (v) => set({ projectKnowledgeUpload: v }),

  setReplayLoading: (v) => set({ replayLoading: v }),

  addUserMessage: (content) => {
    const id = uuid()
    const msg: ChatMessageUI = {
      id, role: 'user',
      blocks: [{ kind: 'text', content }],
      createdAt: new Date(),
    }
    set(s => ({ messages: [...s.messages, msg] }))
    return id
  },

  setMessageId: (localId, serverId) => set(s => ({
    messages: s.messages.map(m => (m.id === localId ? { ...m, id: serverId } : m)),
  })),

  startAssistantMessage: () => {
    const id = uuid()
    set(s => ({
      messages: [...s.messages, { id, role: 'assistant', blocks: [...s.pendingPeer], createdAt: new Date() } satisfies ChatMessageUI],
      pendingPeer: [],
      streamingMsgId: id,
      isStreaming: true,
      stopRequested: false,
      executionStartedAt: (s.attachedExecutionId && s.attachedExecutionId === s.activeExecutionId && s.attachedStartedAt) || Date.now(),
      stepProgress: null,
      statusMessage: null,
      providerFallbackNotice: null,
    }))
    return id
  },

  appendTextChunk: (msgId, chunk) => {
    set(s => ({
      messages: s.messages.map(m => {
        if (m.id !== msgId) return m
        const blocks = [...m.blocks]
        const last = blocks[blocks.length - 1]
        if (last?.kind === 'text') {
          blocks[blocks.length - 1] = { kind: 'text', content: last.content + chunk }
        } else {
          blocks.push({ kind: 'text', content: chunk })
        }
        return { ...m, blocks }
      })
    }))
  },

  appendReasoningChunk: (msgId, chunk) => {
    set(s => ({
      messages: s.messages.map(m => {
        if (m.id !== msgId) return m
        const blocks = [...m.blocks]
        const last = blocks[blocks.length - 1]
        if (last?.kind === 'reasoning') {
          blocks[blocks.length - 1] = { ...last, content: last.content + chunk }
        } else {
          blocks.push({ kind: 'reasoning', content: chunk, collapsed: true, at: Date.now() })   // closed, as after a reload: it opens with a click
        }
        return { ...m, blocks }
      })
    }))
  },

  addToolCall: (msgId, event) => {
    const block: ToolCallBlock = {
      kind: 'tool_call',
      tool_call_id: event.tool_call_id,
      tool_name: event.tool_name,
      tool_input: event.tool_input,
      collapsed: true,   // collapsed by default — compact header view while running
      at: Date.now(),
    }
    set(s => ({
      messages: s.messages.map(m =>
        m.id === msgId ? { ...m, blocks: [...m.blocks, block] } : m
      )
    }))
  },

  // Appends a per-step error inline into the message currently in progress —
  // preserves chronological order when the backend recovers (replans) and
  // keeps streaming more blocks into the same message afterward. See
  // addStreamError below for the fallback (no message in progress yet).
  appendErrorBlock: (msgId, message, errorType, provider) => {
    const block: ErrorBlock = { kind: 'error', message, errorType, provider }
    set(s => ({
      messages: s.messages.map(m =>
        m.id === msgId ? { ...m, blocks: [...m.blocks, block] } : m
      )
    }))
  },

  resolveToolCall: (msgId, event) => {
    set(s => ({
      messages: s.messages.map(m => {
        if (m.id !== msgId) return m
        return {
          ...m,
          blocks: m.blocks.map(b =>
            b.kind === 'tool_call' && b.tool_call_id === event.tool_call_id
              ? { ...b, result: event.result, is_error: event.is_error, collapsed: true }
              : b
          )
        }
      })
    }))
  },

  finalizeMessage: (msgId, usage) => {
    set(s => ({
      messages: s.messages.map(m => {
        if (m.id !== msgId) return m
        return {
          ...m,
          usage,
          // Backend doesn't stream tool_result events — resolve any still-pending
          // tool call blocks so their spinner stops and they show as complete.
          blocks: m.blocks.map(b =>
            b.kind === 'tool_call' && b.result === undefined
              ? { ...b, result: null }
              : b
          ),
        }
      }),
      isStreaming: false,
      stopRequested: false,
      streamingMsgId: null,
    }))
  },

  // Attach usage to the message WITHOUT stopping the stream —
  // used when the 'usage' SSE event arrives before 'done'.
  attachUsage: (msgId, usage) => {
    set(s => ({
      messages: s.messages.map(m =>
        m.id === msgId ? { ...m, usage } : m
      ),
    }))
  },
  // stepProgress intentionally NOT cleared here — ExecutionStatusBar reads it for the
  // fade-out phase after streaming ends. VIEW_RESET clears it on next navigation.

  addStreamError: (message, errorType, provider) => {
    const id = uuid()
    const msg: ChatMessageUI = {
      id, role: 'assistant',
      blocks: [{ kind: 'error', message, errorType, provider }],
      createdAt: new Date(),
    }
    set(s => ({
      messages: [...s.messages, msg],
      isStreaming: false,
      stopRequested: false,
      streamingMsgId: null,
    }))
  },

  // Clearing stopRequested here (not just where isStreaming is set false elsewhere)
  // covers every "streaming ended" call site for free — useSSE.ts
  // ends a run by calling this action.
  setStreaming: (v) => set(s => ({ isStreaming: v, stopRequested: v ? s.stopRequested : false })),
  setStopRequested: (v) => set({ stopRequested: v }),
  setWorkerDown: (v) => set({ workerDown: v }),
  setApproval: (state) => set({ approval: state }),
  clearApproval: () => set({ approval: { status: 'idle' } }),
  setStepLimitGate: (state) => set({ stepLimitGate: state }),
  clearStepLimitGate: () => set({ stepLimitGate: { status: 'idle' } }),
  setStepProgress: (p) => set({ stepProgress: p }),

  // V6.14 — upserts the message's PlanTraceBlock from a step_progress SSE
  // event. Creates the block on first arrival (always 'planning'), then
  // updates it in place — same find-or-create shape as addToolCall/resolveToolCall.
  applyStepProgress: (msgId, event) => {
    set(s => ({
      messages: s.messages.map(m => {
        if (m.id !== msgId) return m

        const existing = m.blocks.find((b): b is PlanTraceBlock => b.kind === 'plan_trace')
        const block: PlanTraceBlock = existing ?? {
          kind: 'plan_trace', goal: '', totalSteps: 0, steps: [],
        }

        const next: PlanTraceBlock = { ...block }
        if (event.goal) next.goal = event.goal
        if (event.total_steps) next.totalSteps = event.total_steps
        if (event.plan_steps && !next.planSteps) next.planSteps = event.plan_steps

        if (event.step_status === 'plan_complete') {
          next.complete = {
            stepsCompleted: event.steps_completed ?? 0,
            stepsFailed:    event.steps_failed ?? 0,
            stepsSkipped:   event.steps_skipped ?? 0,
            replanCount:    event.replan_count ?? 0,
          }
          if (event.goal_verdict) next.goalCheck = { verdict: event.goal_verdict, message: event.goal_verification_message ?? undefined }
        } else if (event.step_status === 'cancelled') {
          next.cancelled = true
        } else if (event.step_status !== 'planning' && event.step_status !== 'awaiting_plan_approval') {
          const rows = [...next.steps]
          const idx = rows.findIndex(r => r.index === event.step_index)
          const row: PlanTraceStepRow = {
            index:  event.step_index,
            title:  event.step_title || rows[idx]?.title || `Step ${event.step_index + 1}`,
            status: event.step_status,
            verificationSummary: event.verification_summary ?? rows[idx]?.verificationSummary,
            verificationIssues:  event.verification_issues  ?? rows[idx]?.verificationIssues,
            replanReason:        event.replan_reason         ?? rows[idx]?.replanReason,
            errorDetail:          event.error_detail           ?? rows[idx]?.errorDetail,
          }
          if (idx >= 0) rows[idx] = row
          else rows.push(row)
          next.steps = rows
        }

        const blocks = existing
          ? m.blocks.map(b => b === existing ? next : b)
          : [...m.blocks, next]
        return { ...m, blocks }
      })
    }))
  },

  setStatusMessage: (msg) => set({ statusMessage: msg }),
  setProviderFallbackNotice: (notice) => set({ providerFallbackNotice: notice }),
  setProviderPromotion: (p) => set({ providerPromotion: p }),

  toggleReasoning: (msgId, blockIdx) => {
    set(s => ({
      messages: s.messages.map(m => {
        if (m.id !== msgId) return m
        return {
          ...m,
          blocks: m.blocks.map((b, i) =>
            i === blockIdx && b.kind === 'reasoning'
              ? { ...b, collapsed: !b.collapsed }
              : b
          )
        }
      })
    }))
  },

  // A `started` frame for a delegation that is already in the message RESETS it (a reconnect replays the whole stream from the first event;
  // appending would show every row twice). Otherwise it adds the delegation.
  startSubagentDelegation: (msgId, start) => {
    const block: SubagentActivityBlock = {
      kind: 'subagent_activity', agentName: start.agentName, key: start.key,
      parentCallId: start.parentCallId, parentDelegation: start.parentDelegation, depth: start.depth,
      provider: start.provider, model: start.model, description: start.description,
      laneId: start.laneId, background: start.background, executionId: start.executionId,
      status: 'running', events: [], startedAt: start.ts, collapsed: false,
    }
    set(s => ({
      messages: s.messages.map(m => {
        if (m.id !== msgId) return m
        const known = m.blocks.some(b => b.kind === 'subagent_activity' && b.key === start.key)
        return { ...m, blocks: known ? m.blocks.map(b => (b.kind === 'subagent_activity' && b.key === start.key ? block : b)) : [...m.blocks, block] }
      })
    }))
  },

  // Consecutive text frames are one paragraph: join them into one row (the backend already sends few, larger frames).
  appendSubagentEvent: (msgId, key, event) => {
    set(s => ({
      messages: s.messages.map(m => {
        if (m.id !== msgId) return m
        return {
          ...m,
          blocks: m.blocks.map(b => {
            if (b.kind !== 'subagent_activity' || b.key !== key || b.status !== 'running') return b
            const last = b.events[b.events.length - 1]
            if (event.event === 'text' && last?.event === 'text') return { ...b, events: [...b.events.slice(0, -1), { ...last, content: last.content + event.content }] }
            return { ...b, events: [...b.events, event] }
          }),
        }
      })
    }))
  },

  finalizeSubagentDelegation: (msgId, key, status, ts, end) => {
    set(s => ({
      messages: s.messages.map(m => {
        if (m.id !== msgId) return m
        return {
          ...m,
          blocks: m.blocks.map(b =>
            b.kind === 'subagent_activity' && b.key === key && b.status === 'running'
              ? { ...b, status, endedAt: ts, collapsed: true, durationMs: end?.durationMs ?? b.durationMs, tokens: end?.tokens ?? b.tokens, provider: end?.provider ?? b.provider, model: end?.model ?? b.model }
              : b
          ),
        }
      })
    }))
  },

  noteStopReason: (key, reason) => {
    set(s => ({
      messages: s.messages.map(m => m.blocks.some(b => b.kind === 'subagent_activity' && b.key === key)
        ? { ...m, blocks: m.blocks.map(b => (b.kind === 'subagent_activity' && b.key === key ? { ...b, stopReason: reason } : b)) }
        : m),
    }))
  },

  closeOpenSubagents: (msgId, ts) => {
    set(s => ({
      messages: s.messages.map(m => {
        // a background delegation outlives the run: its end arrives on the event stream, so it stays open here
        const open = (b: ContentBlock) => b.kind === 'subagent_activity' && b.status === 'running' && !b.background
        if (m.id !== msgId || !m.blocks.some(open)) return m
        return { ...m, blocks: m.blocks.map(b => (open(b) && b.kind === 'subagent_activity' ? { ...b, status: 'cancelled' as const, endedAt: ts, collapsed: true } : b)) }
      })
    }))
  },

  applyTasks: (msgId, list) => {
    set(s => ({
      messages: s.messages.map(m => (m.id === msgId ? { ...m, tasks: { ...(m.tasks ?? {}), [list.key]: list } } : m)),
    }))
  },

  closeOpenTasks: (msgId) => {
    set(s => ({
      messages: s.messages.map(m => {
        if (m.id !== msgId || !m.tasks) return m
        const next: Record<string, TaskListUI> = {}
        for (const [k, l] of Object.entries(m.tasks)) next[k] = l.final ? l : { ...l, final: true, items: closeItems(l.items) }
        return { ...m, tasks: next }
      }),
    }))
  },

  toggleSubagent: (msgId, key) => {
    set(s => ({
      messages: s.messages.map(m => {
        if (m.id !== msgId) return m
        return {
          ...m,
          blocks: m.blocks.map(b =>
            b.kind === 'subagent_activity' && b.key === key
              ? { ...b, collapsed: !b.collapsed }
              : b
          ),
        }
      })
    }))
  },

  truncateMessagesFrom: (msgId) => {
    set(s => {
      const idx = s.messages.findIndex(m => m.id === msgId)
      if (idx === -1) return s
      return { messages: s.messages.slice(0, idx) }
    })
  },

  // Leave the current conversation for an empty one (the next send creates it). Inside a project the
  // empty conversation is the project's own "new conversation" screen.
  startNewConversation: () => set(s => ({
    messages: [], activeConversationId: null, activeExecutionId: null,
    hasMoreMessages: false, nextMessageCursor: null, messagesLoadError: null,
    ...(s.viewMode === 'projects' && s.projectConvId != null
      ? { projectConvId: '__new__', projectConvTitle: 'New conversation' }
      : { viewMode: 'conversation' as const, activeViewTarget: null, replayLoading: false }),
  })),

  reattach: (executionId, startedAt) => set(s => {
    let lastUser = -1
    for (let i = s.messages.length - 1; i >= 0; i--) if (s.messages[i].role === 'user') { lastUser = i; break }
    return {
      messages: lastUser >= 0 ? s.messages.slice(0, lastUser + 1) : s.messages,
      attachedExecutionId: executionId, attachedStartedAt: startedAt, activeExecutionId: executionId,
      isStreaming: true, stopRequested: false,
    }
  }),

  addSuggestion: (msgId, block) => set(s => ({
    messages: s.messages.some(m => m.blocks.some(b => b.kind === 'suggestion' && b.suggestionId === block.suggestionId))
      ? s.messages
      : s.messages.map(m => (m.id === msgId ? { ...m, blocks: [...m.blocks, block] } : m)),
  })),
  addQuestion: (msgId, block) => set(s => {
    const known = block.token !== null && s.messages.some(m => m.blocks.some(b => b.kind === 'question' && b.token === block.token))
    return {
      messages: s.messages.map(m => {
        if (known) return { ...m, blocks: m.blocks.map(b => (b.kind === 'question' && b.token === block.token ? { ...block, ...(b.status !== 'waiting' ? { status: b.status, answers: b.answers } : {}) } : b)) }
        return m.id === msgId ? { ...m, blocks: [...m.blocks, block] } : m
      }),
    }
  }),
  resolveQuestion: (token, outcome, answers, skipped) => set(s => ({
    messages: s.messages.map(m => (m.blocks.some(b => b.kind === 'question' && b.token === token)
      ? { ...m, blocks: m.blocks.map(b => (b.kind === 'question' && b.token === token ? { ...b, status: outcome, ...(answers ? { answers } : {}), ...(skipped ? { skipped } : {}) } : b)) }
      : m)),
  })),

  addPeerMessages: (blocks) => set(s => {
    const key = (b: PeerMessageBlock) => b.messageId ?? b.id
    const known = new Set([...s.messages.flatMap(m => m.blocks.flatMap(b => (b.kind === 'peer_message' ? [key(b)] : []))), ...s.pendingPeer.map(key)])
    const fresh = blocks.filter(b => !known.has(key(b)))
    if (fresh.length === 0) return {}
    // only the message the run is writing now; before its first frame they wait and open that message (startAssistantMessage)
    let lastUser = -1
    for (let i = s.messages.length - 1; i >= 0; i--) if (s.messages[i].role === 'user') { lastUser = i; break }
    const found = s.isStreaming && s.streamingMsgId ? s.messages.findIndex(m => m.id === s.streamingMsgId) : -1
    const at = found > lastUser ? found : -1
    if (at < 0) return { pendingPeer: [...s.pendingPeer, ...fresh] }
    return { messages: s.messages.map((m, i) => (i === at ? { ...m, blocks: [...m.blocks, ...fresh] } : m)) }
  }),
  addRemoval: (msgId, block) => set(s => {
    // a replayed stream repeats a request already answered: keep its outcome
    const known = block.token !== null && s.messages.some(m => m.blocks.some(b => b.kind === 'removal' && b.token === block.token))
    return {
      messages: s.messages.map(m => {
        if (known) return { ...m, blocks: m.blocks.map(b => (b.kind === 'removal' && b.token === block.token ? { ...block, ...(b.status !== 'waiting' ? { status: b.status, results: b.results } : {}) } : b)) }
        return m.id === msgId ? { ...m, blocks: [...m.blocks, block] } : m
      }),
    }
  }),
  resolveRemoval: (token, outcome, results) => set(s => ({
    messages: s.messages.map(m => (m.blocks.some(b => b.kind === 'removal' && b.token === token)
      ? { ...m, blocks: m.blocks.map(b => (b.kind === 'removal' && b.token === token ? { ...b, status: outcome, ...(results ? { results } : {}) } : b)) }
      : m)),
  })),

  closeQuestions: executionId => set(s => ({
    // a question still waiting when its run ends can no longer be answered
    messages: s.messages.map(m => (m.blocks.some(b => b.kind === 'question' && b.status === 'waiting' && b.executionId === executionId)
      ? { ...m, blocks: m.blocks.map(b => (b.kind === 'question' && b.status === 'waiting' && b.executionId === executionId ? { ...b, status: 'cancelled' as const } : b)) }
      : m)).map(m => (m.blocks.some(b => b.kind === 'removal' && b.status === 'waiting' && b.executionId === executionId)
      ? { ...m, blocks: m.blocks.map(b => (b.kind === 'removal' && b.status === 'waiting' && b.executionId === executionId ? { ...b, status: 'cancelled' as const } : b)) }
      : m)),
    ...(s.stepLimitGate.status === 'active' && s.stepLimitGate.event.execution_id === executionId ? { stepLimitGate: { status: 'idle' } as StepLimitGateState } : {}),
    ...(s.approval.status !== 'idle' && (s.approval.event.execution_id || s.activeExecutionId) === executionId ? { approval: { status: 'idle' } as ApprovalState } : {}),
  })),

  closePlan: msgId => set(s => ({
    messages: s.messages.map(m => (m.id !== msgId ? m : {
      ...m,
      blocks: m.blocks.map(b => (b.kind === 'plan_trace' && !b.complete && !b.cancelled ? { ...b, cancelled: true } : b)),
    })),
  })),

  clearMessages: () => set({
    messages: [], activeExecutionId: null,
    attachedExecutionId: null, isStreaming: false, stopRequested: false, streamingMsgId: null, stepLimitGate: { status: 'idle' },
    hasMoreMessages: false, nextMessageCursor: null, messagesLoadError: null, pendingPeer: [],
  }),
  loadMessages: (msgs, hasMore = false, cursor = null) => set({
    messages: msgs, pendingPeer: [], hasMoreMessages: hasMore, nextMessageCursor: cursor, messagesLoadError: null,
  }),
  prependMessages: (older, hasMore, cursor) => set(s => {
    // One assistant turn can run across the page boundary (a long tool round): join the two halves.
    const last = older[older.length - 1]
    const first = s.messages[0]
    const join = last?.role === 'assistant' && first?.role === 'assistant' && first.id !== s.streamingMsgId
      && !isSummaryMessage(last) && !isSummaryMessage(first)
    return {
      messages: join
        ? [...older.slice(0, -1), mergeAssistantMessages(last, first), ...s.messages.slice(1)]
        : [...older, ...s.messages],
      hasMoreMessages: hasMore,
      nextMessageCursor: cursor,
    }
  }),
}))
