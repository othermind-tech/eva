// ============================================================
// EVA API — TypeScript types derived from backend Pydantic models
// Covers all 46 documented endpoints
// ============================================================

// ─── Auth ───────────────────────────────────────────────────
// email is REQUIRED by backend (EmailStr validation)
export interface SignupRequest  { username: string; password: string; email: string }
// Login uses OAuth2PasswordRequestForm (form-encoded, not JSON) — handled in api/auth.ts
export interface LoginRequest   { username: string; password: string }
export interface AuthResponse   {
  access_token:  string
  token_type:    string
  expires_in:    number   // seconds until access token expires (24h = 86400)
  refresh_token: string   // opaque 64-char token, valid 7 days; rotated on each refresh
}
export interface UserInfo       { id: string; username: string; email?: string }

// ─── Session config ─────────────────────────────────────────
export type AgentMode        = 'auto' | 'chat' | 'plan_execute'
export type ToolApprovalMode = 'auto' | 'always_ask' | 'per_conversation'
/** P-32: what EVA does when a task reaches its step limit: ask (default) or carry on without asking (a safety ceiling of 300 tool calls stays) */
export type StepLimitMode = 'ask' | 'keep_going'
export type SkillsMode       = 'auto' | 'enabled' | 'disabled'
export type Provider         = 'anthropic' | 'openai' | 'groq' | 'litellm' | 'ollama' | string


export interface FallbackEntry { provider: Provider; model: string }

// ─── Tool Hooks (Section 48 — B-053 V4.30 / Section 56 — B-064 V4.45) ────────
export type HookEvent   = 'pre' | 'post' | 'session_start' | 'prompt_submit' | 'stop'
export type HookHandler = 'audit_log' | 'deny_always' | 'path_guard' | 'redact_env_vars' | 'redact_pii'
export type HookType    = 'builtin' | 'command' | 'http'

export interface HookDefinition {
  tool:      string          // exact tool name or "*" for all tools
  event:     HookEvent
  type?:     HookType        // V4.45: builtin (default/compat) | command | http
  // type="builtin"
  handler?:  HookHandler
  config?:   Record<string, unknown>
  // type="command"
  command?:  string          // script name from Script Manager
  timeout?:  number          // seconds, default 30
  async_?:   boolean         // not allowed for pre / prompt_submit
  // type="http"
  url?:      string
  headers?:  Record<string, string>
}

// ─── Hook Scripts (Section 56 — B-064 V4.45) ─────────────────────────────────
export interface HookScript {
  id:          string
  name:        string
  description: string | null
  filename:    string
  size_bytes:  number
  created_at:  string
  updated_at:  string | null
}

export interface HookScriptListResponse {
  scripts: HookScript[]
  total:   number
}

export type ReasoningLevel = 'minimal' | 'low' | 'medium' | 'high' | 'xhigh'
export const REASONING_LEVELS: ReasoningLevel[] = ['minimal', 'low', 'medium', 'high', 'xhigh']

export interface SessionConfig {
  provider?:               Provider
  model?:                  string
  tools_enabled?:          string[]
  system_prompt?:          string
  reasoning?:              ReasoningLevel | null   // null = off; boolean shim accepted by backend during transition
  tool_approval_mode?:     ToolApprovalMode
  // S-17 — who decides a change to a project's policies.eva: always_ask (default) | per_conversation | auto.
  // Independent of tool_approval_mode. POST /set-session keeps the current value when it is not sent.
  policy_approval_mode?:   ToolApprovalMode
  // S-13 — the user's own protected files and folders (gitignore-like patterns). The built-in list is read-only
  // and comes from GET /session/permissions.
  protected_paths?:        string[]
  allowed_authorities?:    string | string[]  // comma-sep string or array from API response
  agent_mode?:             AgentMode
  fallback_chain?:         FallbackEntry[]
  user_memory_enabled?:    boolean
  agent_memory_enabled?:   boolean
  skills_mode?:            SkillsMode
  tool_hooks?:             HookDefinition[]
  shell_readonly?:         boolean           // V4.44 — block non-read-only shell commands
  user_timezone?:          string | null     // IANA tz, e.g. "Asia/Kolkata" (V5.5)
  user_location?:          string | null     // free text, e.g. "Mumbai, India" (V5.5)
  user_language?:          string | null     // BCP-47, e.g. "en-IN" (V5.5)
  agent_scope_key?:        string | null     // still returned, but ignored since Q-02: agent memory belongs to the conversation's project
  require_plan_approval?:  boolean           // V6.13 — gate PEV executions behind plan approval
  max_step_extensions?:    number            // V6.13 — how many times EVA asks before it stops at the step limit (0 = it does not ask and ends the run at the limit with its best answer)
  // P-32: not defaulted in sessionStore (the autosave sends the whole config; a default sent before GET /session loads would reset a stored 'keep_going').
  // Left out, the backend keeps the stored value; the UI reads it with a fallback to 'ask'.
  step_limit_mode?:        StepLimitMode
  pii_redaction_enabled?:  boolean           // S-03 (V6.47) — redact PII from chat messages before storage/LLM; default false
  pev_lookahead_skip_enabled?: boolean       // A-21 (Section 93) — skip already-satisfied future PEV steps; default TRUE (opt-out, unlike pii_redaction_enabled)
}

// Full session response from GET /session — superset of SessionConfig
export interface SessionResponse extends SessionConfig {
  status:               string
  allowed_authorities:  string[]   // array form in GET /session response
  warnings?:            string[]
}

// ─── CDP-embedded preview pane (browser automation) ───────────────────────
// Backend: core/mcp/preview_registry.py + api/session.py. Deliberately not
// part of SessionConfig/SessionResponse — this is infrastructure plumbing
// registered once by Electron's own CDP relay, not a user preference, and
// is gone on every backend restart (in-memory only, never persisted).
export interface PreviewEndpointItem {
  name:           string
  cdp_endpoint:   string
  registered_at:  string   // ISO-8601
}
export interface PreviewEndpointsResponse {
  endpoints: Record<string, PreviewEndpointItem>
}

// S-12 — the risk gate. `risk_guard`: when EVA asks before a call it judges risky (high = only high risk, the default; medium = also
// medium risk; off = never). `decision_analyzer`: an optional second opinion on a call from a model or a service the user chooses; it
// can only make a call riskier. The token of a decision service is write-only: the setting only says whether one is saved.
export type RiskGuard = 'high' | 'medium' | 'off'
export type AnalyzerScope = 'risky' | 'all'
export interface DecisionAnalyzer {
  kind:            'model' | 'endpoint'
  scope:           AnalyzerScope
  timeout_seconds: number
  share_task:      boolean
  provider?:       string
  model?:          string
  url?:            string
  token_set?:      boolean
}
export type DecisionAnalyzerRequest =
  | { kind: 'none' }
  | { kind: 'model';    provider: string; model: string; scope: AnalyzerScope; timeout_seconds: number; share_task: boolean }
  | { kind: 'endpoint'; url: string;                     scope: AnalyzerScope; timeout_seconds: number; share_task: boolean }

// GET /session/permissions
export interface SessionPermissions {
  tool_approval_mode:   ToolApprovalMode
  allowed_authorities:  string
  policy_approval_mode: ToolApprovalMode
  protected_paths:      string[]
  protected_paths_defaults:         string[]   // the built-in list: read-only; empty when the deployment turned it off
  protected_paths_defaults_enabled: boolean
  memory_fact_rewind_choice?: 'ask' | 'delete' | 'keep'   // TR-08: what a rewind does with facts learned in the removed turns
  attachment_delete_choice?:  AttachmentDeleteChoice       // DB-05: what deleting a conversation does with the library files only it used
  risk_guard?:          RiskGuard
  decision_analyzer?:   DecisionAnalyzer | null
}

// PATCH /session/permissions: a field that is left out keeps its current value; 422 on an invalid one
export interface SessionPermissionsUpdate {
  tool_approval_mode?:   ToolApprovalMode
  allowed_authorities?:  string
  policy_approval_mode?: ToolApprovalMode
  protected_paths?:      string[]
  memory_fact_rewind_choice?: 'ask' | 'delete' | 'keep'
  attachment_delete_choice?:  AttachmentDeleteChoice
  risk_guard?:           RiskGuard
  decision_analyzer?:    DecisionAnalyzerRequest
  decision_analyzer_token?: string   // write-only: "" clears the saved token; leave it out to keep it
}
// What PATCH /session/permissions answers: the saved values (the built-in list is only on the GET)
export interface SessionPermissionsUpdateResult {
  status:               string
  tool_approval_mode:   ToolApprovalMode
  allowed_authorities:  string
  policy_approval_mode: ToolApprovalMode
  protected_paths:      string[]
  memory_fact_rewind_choice?: 'ask' | 'delete' | 'keep'
  attachment_delete_choice?:  AttachmentDeleteChoice
  risk_guard?:          RiskGuard
  decision_analyzer?:   DecisionAnalyzer | null
}

// ─── Chat ───────────────────────────────────────────────────
export interface ChatRequest  { message: string; conversation_id?: string; project_id?: string }
// `user_message_id` is the id the backend gave the user message it just recorded: the same id the message list
// returns later, so edit and retry can cut the transcript at it (a locally added message has only a local id).
export interface ChatResponse { conversation_id: string; execution_id: string; status: string; execution_mode?: string; user_message_id?: string }

// ─── SSE Event types ────────────────────────────────────────
export type SSEEventType =
  | 'tasks'
  | 'init'
  | 'text'
  | 'reasoning'
  | 'tool_call'
  | 'tool_result'
  | 'approval_required'
  | 'plan_approval_required'
  | 'usage'
  | 'error'
  | 'ping'
  | 'finish'
  | 'done'
  | 'subagent'
  | 'step_progress'
  | 'status'
  | 'provider_fallback'
  | 'step_limit_reached'
  | 'cancelled'
  | 'question_required'
  | 'question_resolved'
  | 'task_suggested'
  | 'removal_required'
  | 'removal_resolved'
  | 'message_received'

// UX-03: the model asks the user questions in the middle of a run (the `ask_user` tool). The run waits; the answer is the tool's result.
export interface AskOption   { label: string; description?: string | null }
export interface AskQuestion { question: string; header: string; options: AskOption[]; multi_select?: boolean }
export type QuestionOutcome = 'answered' | 'dismissed' | 'timed_out' | 'cancelled'
/** by question text: a label (or the user's own words) for one choice, a list for several */
export type QuestionAnswers = Record<string, string | string[]>

// A task the model offers as a card while it works on something else. The run is not paused: the card waits for a click.
export type TaskSuggestionStatus = 'open' | 'started' | 'dismissed' | 'withdrawn' | 'expired'
export interface TaskSuggestion {
  id: string
  conversation_id: string          // the chat that offered it
  execution_id: string | null
  project_id: string | null
  title: string
  description: string
  status: TaskSuggestionStatus
  created_at: string
  resolved_at: string | null
  resolved_by: 'user' | 'model' | 'rewind' | 'expired' | null
  resolution_note: string | null
  started_conversation_id: string | null
  started_execution_id: string | null
  /** only from GET /task-suggestions/{id} and the start answer: the whole first message of the new chat (null in lists and events) */
  prompt?: string | null
}
/** POST /task-suggestions/{id}/start: like POST /chat, plus the card */
export interface TaskSuggestionStart {
  suggestion: TaskSuggestion
  conversation_id: string
  execution_id: string
  status: 'accepted'
  execution_mode: string
  user_message_id: string
}

export interface SSEBase        { type: SSEEventType; timestamp: number }
export interface SSEText        extends SSEBase { type: 'text';      content: string }
export interface SSEReasoning   extends SSEBase { type: 'reasoning'; content: string }
export interface SSEToolCall    extends SSEBase {
  type: 'tool_call'
  tool_name: string
  tool_input: Record<string, unknown>
  tool_call_id: string
}
export interface SSEToolResult  extends SSEBase {
  type: 'tool_result'
  tool_name: string
  tool_call_id: string
  result: unknown
  is_error?: boolean
}
// What the approval is for: a tool call ('tool'), a change to the project's policies.eva ('policy', S-17: the tool
// is project_artifact_write and args_preview shows the change) or a protected file or folder ('path', S-13: the
// tool is the file tool, and `note` says which protected pattern matched) or a call the risk gate judged risky
// ('risk', S-12: `note` is ready-made text that starts with the level; approving covers that one call only).
// An older backend sends no scope.
// 'delegation' (2026-12-02): something would start another helper after the user stopped one in the same run. Rejecting it does NOT stop the run.
export type ApprovalScope = 'tool' | 'policy' | 'path' | 'risk' | 'delegation'

export interface SSEApprovalRequired extends SSEBase {
  type: 'approval_required'
  execution_id: string
  approval_token: string
  tool_name: string
  tool_input?: Record<string, unknown>     // not sent by the backend today; args_preview is the real field
  args_preview?: string                    // the arguments as compact JSON, sensitive keys redacted, long values cut
  authority: string
  description?: string
  scope?: ApprovalScope
  note?: string | null                     // why the user is asked, when that is not obvious from the tool
  expires_at?: number                      // epoch seconds: when the wait ends (a daemon run is cancelled then)
  // (2026-12-07) what the call is for, in the model's words (`shell` / `background_process` take a `description` argument), else the
  // plan step's title, else null. One line, at most 200 characters. The model's claim, never checked against the command.
  purpose?: string | null
}
export interface SSEPlanApprovalRequired extends SSEBase {
  type: 'plan_approval_required'
  execution_id: string
  plan_approval_token: string
  plan: PlanApprovalPlan
}
export interface SSEUsage  extends SSEBase {
  type: 'usage'
  // B-066 / V4.32 field names (backend fixed in stream_buffer.py)
  prompt_tokens:     number
  completion_tokens: number
  reasoning_tokens:  number | null
  total_tokens:      number
  provider?:         string
  model?:            string
}
export interface SSEError  extends SSEBase {
  type:        'error'
  message:     string
  error_type?: string   // 'tool_call_failed' | 'invalid_tool_arguments' | 'provider_error' | 'timeout'
  provider?:   string
  code?:       string
  details?:    Record<string, unknown>
}
export interface SSEStatus          extends SSEBase { type: 'status'; message: string }
export interface SSEFinish          extends SSEBase { type: 'finish'; stop_reason?: string }
export interface SSEDone            extends SSEBase { type: 'done' }
// Emitted the moment the execution's broker status flips to `cancelled` —
// arrives right before `finish`/`done` on the same connection, carrying the
// reason `done` alone doesn't (e.g. "user" for an explicit Stop click).
/** `reason`: 'user' (Stop, a refused tool call, a rejected plan) or 'approval_timeout' (nobody answered), the latter with a `message` to show */
export interface SSECancelled       extends SSEBase { type: 'cancelled'; reason?: string; message?: string }
export interface SSEInit            extends SSEBase { type: 'init';  conversation_id: string }
export interface SSEPing            extends SSEBase { type: 'ping' }
export interface SSEProviderFallback extends SSEBase {
  type:     'provider_fallback'
  provider: string   // provider now actually serving the response
  model:    string   // model now actually serving the response
}

// V6.13 — ReAct step budget exhausted; offers the user a chance to extend it
export interface SSEStepLimitReached extends SSEBase {
  type: 'step_limit_reached'
  execution_id: string
  step_extension_token: string
  steps_used: number
  max_steps: number
  extensions_used: number
  extensions_max: number
  // P-32: the question can be asked because of the safety ceiling (a number of tool calls in the whole task), not an ordinary limit. Then
  // steps_used / max_steps / extensions_* are the ordinary limit's numbers and mean nothing; say tool_calls_total instead.
  // Optional only so an older backend (without these) still works: read `ceiling === true`.
  ceiling?:             boolean
  tool_calls_total?:    number
  tool_call_ceiling?:   number
}

// G-003 — Subagent delegation events (event: subagent frames)
export interface SSESubagent extends SSEBase {
  type:       'subagent'
  event:      'started' | 'text' | 'tool_call' | 'completed' | 'failed'
  agent_name: string
  content:    string
  tool_name:  string | null
  // 2026-12-01/02 — every field below is additive and may be missing (an older backend, an older lane): treat all as optional
  parent_call_id?:    string | null   // the delegating tool call; with agent_name it names one delegation
  parent_delegation?: string | null   // nested: the outer delegation's parent_call_id (null when the main agent started it)
  depth?:             number          // 1 = started by the main agent; at most 3
  provider?:          string | null
  model?:             string | null
  description?:       string | null   // null for an agent made on the fly: show agent_name
  started_at?:        number          // epoch seconds (on `started`)
  duration_ms?:       number          // on completed / failed
  tokens?:            { prompt: number; completion: number }
  success?:           boolean         // on `completed`; a failed delegation sends `failed`, then `completed` with success: false
  status?:            'completed' | 'failed' | 'cancelled'   // on completed / failed: how it ended (a stopped delegation is `cancelled`)
  lane_id?:           string | null   // on `started`: the id the stop call and the list rows use; null = no stored record, it cannot be stopped
  background?:        boolean         // on `started`: the delegation may outlive the run's stream
  execution_id?:      string | null   // on `started`: the delegation's own execution
}

// T-04 — the live checklist of a run. `event: tasks` always carries the WHOLE list: replace what is shown, never merge. One list is named by
// the pair (agent, parent_call_id); "orchestrator" with a null id is the main agent's list. `final: true` is the last event of a list.
export type TaskStatus = 'pending' | 'in_progress' | 'done' | 'dropped' | 'failed' | 'skipped' | 'not_finished'
export interface TaskItem { id: number | string; title: string; status: TaskStatus }
export interface SSETasks extends SSEBase {
  type:            'tasks'
  agent:           string
  parent_call_id:  string | null
  source:          'tool' | 'plan'
  final:           boolean
  tasks:           TaskItem[]
}

// PEV loop — step lifecycle progress event
// V6.14: single source of truth for PEV narration — the backend no longer
// sends "Planning...", "Verifying step...", etc. as markdown TextChunks
// mixed into the answer; all of that detail now arrives structured here.
export interface PlanStepMeta {
  index:        number
  title:        string
  description:  string
  tool_hint?:   string | null
}

export interface SSEStepProgress extends SSEBase {
  type:        'step_progress'
  step_index:  number   // 0-based
  total_steps: number
  step_title:  string
  step_status: 'planning' | 'awaiting_plan_approval' | 'running' | 'verifying'
             | 'completed' | 'failed' | 'replanning' | 'replan_skipped'
             | 'plan_complete' | 'cancelled'
             | 'skipped'   // A-21 — agent never ran for this step; verification_summary says which earlier step covered it. A plan stopped by a model error also skips its remaining steps, the final one included.
  goal:        string
  plan_steps?:            PlanStepMeta[] | null
  verification_summary?:  string | null
  verification_issues?:   string | null
  replan_reason?:          string | null
  error_detail?:            string | null
  steps_completed?:         number | null
  steps_failed?:             number | null
  steps_skipped?:            number | null   // A-21 — plan_complete only; never folded into steps_completed
  replan_count?:             number | null
  // A-20 — plan_complete only: the independent check of the finished plan (the criteria are on the stored plan row, not here)
  goal_verdict?:              GoalVerdict | null
  goal_verification_message?: string | null
}
export type GoalVerdict = 'success' | 'pending' | 'not_successful'
export interface GoalCriterion { criterion: string; met: boolean | null; evidence?: string | null }

export interface SSEQuestionRequired extends SSEBase {
  type: 'question_required'; execution_id: string; question_token: string; call_id?: string
  questions: AskQuestion[]; expires_at?: number | null
}
export interface SSEQuestionResolved extends SSEBase {
  type: 'question_resolved'; execution_id: string; question_token: string; outcome: QuestionOutcome; answers?: QuestionAnswers | null
  /** the questions the user skipped one by one (requested 2026-12-07) */
  skipped?: string[] | null
}

// P-29 (2026-12-07): the model asks to remove child chats (chats started for one job, from a task card) once their work is in. The run waits
// (`awaiting_input`) in every approval mode; declining or no answer does not end it. Cleanup, not undo: what the children produced stays.
export type RemovalOutcome = 'removed' | 'declined' | 'timed_out' | 'cancelled'
export interface RemovalChat {
  id: string; title: string | null; parent_id: string | null; parent_title: string | null
  /** 1 = a direct child of the asking chat */
  depth: number; last_activity: string | null; bytes: number; files: number
  /** "deleted": too large for the trash, deleted permanently */
  destination: 'trash' | 'deleted'
  /** "running": a run is going there; that chat and everything below it is left */
  skip: null | 'running'
}
export interface RemovalProcess { id: string; command: string; chat_id: string | null; chat_title: string | null }
export interface RemovalSetUp {
  id: string; kind: 'daemon' | 'agent'; name: string
  /** delete: the child created it; restore: it added a schedule or trigger to an existing one (`detail` says what is put back) */
  action: 'delete' | 'restore'
  detail: string | null; chat_id: string | null; chat_title: string | null
  /** ticked at first when true */
  default: boolean
  flag: null | 'changed_since' | 'in_use' | 'unknown'
  flag_note: string | null
}
export interface RemovalLibraryFile { attachment_id: string; name: string; bytes: number; chat_id: string | null; removable: boolean }
export interface RemovalPlan {
  reason: string | null
  trash_days: number
  chats: RemovalChat[]
  processes: RemovalProcess[]
  set_up: RemovalSetUp[]
  library_files: RemovalLibraryFile[]
  totals: { chats: number; bytes: number; to_trash: number; deleted: number }
}
export interface RemovalResults {
  chats?: { id: string; title: string | null; outcome: 'trashed' | 'deleted' | 'kept' | 'skipped'; why?: string | null }[]
  processes?: { id: string; outcome: 'stopped' | 'already_ended' }[]
  set_up?: { id: string; name: string; outcome: 'deleted' | 'restored' | 'kept' | 'skipped'; why?: string | null }[]
  library_files?: { deleted: number }
  /** the removal itself failed (outcome is then `declined`): nothing was removed */
  error?: string
}
export interface SSERemovalRequired extends SSEBase {
  type: 'removal_required'; execution_id: string; removal_token: string; call_id?: string; plan: RemovalPlan; expires_at?: number | null
}
export interface SSERemovalResolved extends SSEBase {
  type: 'removal_resolved'; execution_id: string; removal_token: string; outcome: RemovalOutcome; results?: RemovalResults | null
}
// P-30: how a message between a parent chat and a child arrived, and between whom: `detail` on a `type: "message"` history row and the
// fields of the `message_received` stream frame. `how`: `woke` (it started the turn), `next_step` (a running run took it in), `next_turn`
// (held past the wake cap; the chat's next turn took it in at its start). `from_execution_id` is set when a background helper sent it.
export interface PeerMessageDetail {
  message_id: string; how: 'woke' | 'next_step' | 'next_turn'; direction: 'to_parent' | 'to_child'; kind: 'message' | 'report'
  from_conversation_id: string; from_execution_id: string | null; from_name: string
  to_conversation_id: string; to_execution_id: string | null; to_name: string
}
/** The message as the receiving model reads it (`content`), on the receiving run's stream: first for a run it woke, else before the model call that reads it */
export interface SSEMessageReceived extends SSEBase, PeerMessageDetail { type: 'message_received'; execution_id: string; content: string }
export interface RemovalAnswer {
  removal_token: string; approve: boolean
  /** exactly what to remove (what the user left ticked) */
  remove_set_up?: string[]
  delete_attachment_ids?: string[]
  /** keeps that chat and everything below it */
  keep_chats?: string[]
}

export interface SSETaskSuggested extends SSEBase { type: 'task_suggested'; execution_id: string; suggestion: TaskSuggestion }

export type SSEEvent =
  | SSETaskSuggested
  | SSEQuestionRequired | SSEQuestionResolved
  | SSERemovalRequired | SSERemovalResolved
  | SSEMessageReceived
  | SSEInit | SSEText | SSEReasoning | SSEToolCall | SSEToolResult
  | SSEApprovalRequired | SSEPlanApprovalRequired | SSEUsage
  | SSEError | SSEFinish | SSEDone | SSEPing | SSESubagent | SSEStepProgress | SSEStatus | SSETasks
  | SSEProviderFallback | SSEStepLimitReached | SSECancelled

// ─── Conversations ───────────────────────────────────────────
// Backend field: id (not conversation_id)
export interface Conversation {
  id:              string
  user_id?:        string
  session_id?:     string
  title?:          string
  system_prompt?:  string | null   // B-054 — per-conversation persona
  project_id?:     string | null   // B-056 — project linkage
  created_at:      string
  updated_at:      string
}

// Backend field: id (not message_id), content is Optional[str]
export interface Message {
  id:              string
  conversation_id: string
  role:            'user' | 'assistant' | 'tool'
  content:         string | null
  type?:           'text' | 'tool_call' | 'tool_result' | string
  tool_name?:      string
  tool_call_id?:   string
  tool_args?:      Record<string, unknown> | null
  tool_result?:    Record<string, unknown> | string | null
  is_error?:       boolean
  created_at:      string
  // TR-07: the model's reasoning on the first `tool_call` row of a round and on an answer
  reasoning?:      string | null
  // TR-07: for the row types `plan`, `approval`, `error` and `summary` (their `content` is a one-line summary or the text)
  detail?:         Record<string, unknown> | null
}

// ─── Rewind, undo, fork, Summarize from here (backend TR-08 / TR-09) ─────────────────────
export type RewindMode = 'conversation_and_changes' | 'conversation_only' | 'changes_only'
export type MemoryFactChoice = 'ask' | 'delete' | 'keep'

// GET /conversations/{id}/rewind-preview?to=<message id>. Read only.
export interface RewindFile { path: string; action: 'restore' | 'delete' | 'mkdir' | string; conflict?: boolean; tool?: string }
export interface RewindNotRestored { path: string; reason: string; reason_text?: string; tool?: string }
export interface RewindEntity { line: string; tool?: string; effect_id?: string }
export interface RewindShellCommand {
  line: string
  counts?: { created?: number; modified?: number; deleted?: number }
  not_restored?: unknown[]
}
export interface RewindMemoryFact { id: string; scope: string; text: string }
export interface RewindPreview {
  from_message_id:        string | null
  from_seq:               number | null
  has_changes:            boolean               // false: no change options, the plain conversation rewind only
  files:                  RewindFile[]
  conflicts:              string[]              // paths somebody else changed since EVA last wrote them
  unchanged_files:        number
  not_restored:           RewindNotRestored[]
  restore_points_missing: number                // files whose restore point was dropped by the size limits
  entities:               RewindEntity[]        // daemons, agents, wakeups ... that would be undone (a sentence each)
  cannot_undo:            string[]
  shell_commands:         RewindShellCommand[]
  scan_incomplete:        boolean
  memory_facts:           RewindMemoryFact[]
  memory_choice:          MemoryFactChoice
  memory_choice_required: boolean               // facts exist and the choice is "ask": the dialog must ask
  modes:                  RewindMode[]
  last_rewind:            { can_undo?: boolean; mode?: RewindMode } & Record<string, unknown>
}

export interface RewindRequest {
  to_message_id:          string
  mode:                   RewindMode
  confirm:                true                  // the backend refuses without it
  skip_paths?:            string[]
  memory_facts?:          'delete' | 'keep'
  remember_memory_choice?: boolean
}
export interface RewindFileResult { path: string; status: 'restored' | 'deleted' | 'skipped' | 'failed' | string; conflict?: boolean; reason?: string }
export interface RewindEntityResult { effect_id?: string; tool?: string; line: string; status: 'undone' | 'already_gone' | 'failed' | 'unsupported' | string; detail?: string }
export interface RewindResult {
  mode:              RewindMode
  from_message_id:   string
  messages_removed:  number
  stopped_executions: number
  restore_id:        string | null
  files:             RewindFileResult[]
  entities:          RewindEntityResult[]
  not_restored:      RewindNotRestored[]
  conflicts_skipped: string[]
  memory_facts:      { choice?: string; deleted?: number; kept?: number }
  conversation_empty: boolean                   // the first turn went: the title was cleared
  suggestions_withdrawn?: number                // task cards the model offered in the removed turns were withdrawn
  can_undo:          boolean
}
export interface UndoRewindResult {
  undone: boolean
  mode?: RewindMode | null
  files: RewindFileResult[]
  entities: RewindEntityResult[]
  memory_facts_restored: number
  suggestions_reopened?: number                 // the cards the rewind withdrew are open again
}
export interface RewindState { can_undo: boolean; mode?: RewindMode; closed_by_a_new_message?: boolean; memory_facts_deleted?: number }

export interface ForkResult {
  conversation_id: string
  title: string | null
  project_id: string | null
  forked_from_conversation_id: string
  forked_from_message_id: string
  records: number
  // A conversation with no project gets a one-time copy of its scratch folder (empty object for a project conversation)
  files: {
    copied?: number; bytes?: number; skipped_protected?: string[]; skipped_large?: number; skipped_other?: number
    truncated?: boolean; rolled_back?: boolean; may_differ?: string[]; error?: string | null
  }
}
export interface SummarizeFromResult { summary: string; from_message_id: string; records: number; row_id?: string; row?: Message }

// ─── Tools ───────────────────────────────────────────────────
export interface ToolParameter {
  name:        string
  type:        string
  description: string
  required?:   boolean
}
export interface Tool {
  name:        string
  description: string
  parameters?: ToolParameter[]
  type:        'default' | 'mcp' | 'custom'
  source?:     string
  authority?:  'read_only' | 'mutating' | 'destructive' | string
}

// ─── Providers ───────────────────────────────────────────────
// Matches backend ModelCapabilityOut (static capability registry)
export interface ModelInfo {
  model:               string    // model ID (e.g. "claude-opus-4-5")
  max_context_tokens:  number | null
  supports_vision?:    boolean
  supports_reasoning?: boolean
  cost_per_input_token?:  number | null
  cost_per_output_token?: number | null
}
// V4.3 (B-016): GET /providers/capabilities — static capability registry
// Note: Ollama is NOT returned here (it has no fixed model catalogue)
export interface ProviderInfo {
  provider:    string   // was "name" in V3; matches backend "provider" field
  model_count: number
  models:      ModelInfo[]
  is_native:   boolean  // EVA has a dedicated native handler
  is_local:    boolean  // local inference, no API cost (ollama)
}

// V4.5: GET /providers/list — the backend's curated provider list for the frontend dropdowns
// Replaces the removed GET /providers endpoint for dropdown population
export interface ProviderListItem {
  provider:      string   // canonical id — pass directly to set-session and /models
  display_name:  string   // human-friendly label (e.g. "Groq", "Ollama (Local)")
  is_native:     boolean  // EVA has a dedicated native handler
  is_local:      boolean  // local inference, no API cost (ollama)
  is_configured: boolean  // API key present on server (or Ollama host reachable)
  // Section 98 (V6.59) — configured AND EVA has a working chat path. Selectors
  // (session / agent / daemon / fallback) filter on THIS, never is_configured.
  chat_ready:    boolean
}

// V4.5: GET /providers/{provider}/models/{model_id}/capabilities
// Per-model capability profile — fetched after model selection for badge display
export interface ModelCapabilities {
  provider:                  string
  model_id:                  string          // bare model name (no provider prefix)
  max_context_tokens:        number | null
  max_output_tokens:         number | null
  supports_streaming:        boolean | null
  supports_tool_calls:       boolean | null
  supports_reasoning:        boolean | null
  reasoning_levels?:         string[] | null   // ordered weakest→strongest; null = no level data
  reasoning_can_disable?:    boolean | null    // false = model always reasons, Off unavailable
  supports_vision:           boolean | null
  supports_json_schema:      boolean | null
  supports_file_upload:      boolean | null
  supports_usage_reporting:  boolean | null
  cost_per_input_token:      number | null   // USD per token; null = unknown
  cost_per_output_token:     number | null
  tool_call_reliability:     'reliable' | 'unreliable' | null
  source:                    'registry' | 'litellm' | 'unknown'
}

// V4.3 (B-024): GET /providers/{provider}/models — live model listing with TTL cache
export interface LiveModelOut {
  model_id:              string
  display_name:          string | null
  context_window:        number | null
  owned_by:              string | null
  active:                boolean
  cost_per_input_token:  number | null  // null if pricing unavailable
  cost_per_output_token: number | null
  // Section 98 (V6.59) — null = unknown (no capability data); agent_usable is
  // false for models the agent loop can't drive (embedding/image/audio, or
  // known to lack tool calling). Unknown counts as usable.
  supports_tool_calls:   boolean | null
  agent_usable:          boolean
}
export interface LiveProviderModelsOut {
  provider:    string
  is_native:   boolean
  is_local:    boolean
  chat_ready:  boolean
  model_count: number
  cached:      boolean   // true = result from TTL cache
  models:      LiveModelOut[]
}

// V4.3 (B-023): GET /providers/costs — aggregated spend per (provider, model)
export interface ProviderCostRow {
  provider:                string
  model:                   string
  total_executions:        number
  total_prompt_tokens:     number
  total_completion_tokens: number
  total_tokens:            number
  total_cost_usd:          number | null   // null if pricing was unavailable
}
export interface ProviderCostsOut {
  user_id:              string
  period_start:         string | null
  period_end:           string | null
  rows:                 ProviderCostRow[]
  grand_total_tokens:   number
  grand_total_cost_usd: number | null   // null if ANY row has no pricing
}

// TR-11: GET /providers/{provider}/balance — remaining credit on the provider account, one shape for
// every provider. `details` is provider-specific and is read defensively in lib/balance.ts.
export interface ProviderBalance {
  provider:  string
  supported: boolean         // false = this provider has no balance API (HTTP 200, not an error); `reason` says why
  reason:    string | null
  available: number | null   // one number in `currency`; null with several currencies or only a percentage
  currency:  string | null
  usable:    boolean | null  // will a call work right now; null = unknown (never warn on null)
  details:   Record<string, unknown> | null
  source:    'provider_api' | 'none'
  as_of:     string | null   // ISO-8601 UTC time the figure was read (the backend caches a minute)
  stale:     boolean         // an older figure, served because the provider could not be reached just now
}

// V4.4 (B-025): POST /secrets/{provider} — runtime API key upsert
export interface SecretWriteResponse {
  provider:   string
  key_name:   string          // e.g. "GROQ_API_KEY" — safe to display; never the key value
  configured: boolean
  valid:      boolean | null  // true=validated; false=rejected by provider; null=skipped
  message:    string
}

// Section 99 (V6.59 Phase 4a): DELETE /secrets/{provider}
export interface SecretInUse {
  session_primary:  boolean
  fallback_entries: number
  agents:           string[]
  daemons:          string[]
}
export interface SecretDeleteResponse {
  provider:   string
  key_name:   string
  deleted:    boolean   // false = there was no stored key (still 200, idempotent)
  configured: boolean   // always false after a delete
  in_use:     SecretInUse
  warnings:   string[]
  message:    string
}

// V4.4 (B-025): GET/POST /secrets/ollama/base-url
export interface OllamaBaseUrlResponse {
  base_url:  string
  reachable: boolean | null   // null if probe errored
}

// ─── Executions ──────────────────────────────────────────────
export type StepStatus = 'pending' | 'running' | 'completed' | 'failed' | 'skipped'

export interface ExecutionStep {
  step_id:     string
  step_number: number
  action:      string
  description: string
  status:      StepStatus
  result?:     string
  error?:      string
  started_at?: string
  ended_at?:   string
  tool_calls?: SSEToolCall[]
}

export interface ExecutionPlan {
  plan_id:     string
  execution_id: string
  goal:        string
  steps:       ExecutionStep[]
  created_at:  string
}

// V6.13 — the plan shape carried by the plan_approval_required SSE event and
// the plan-decision "edit" payload. Deliberately distinct from ExecutionPlan
// (which describes a stored/executed plan) — this is the pre-execution,
// user-editable draft shape, keyed by array position rather than step_id.
export interface PlanApprovalStep {
  index?:       number
  title:        string
  description?: string
  tool_hint?:   string | null
}
export interface PlanApprovalPlan {
  goal:  string
  steps: PlanApprovalStep[]
}

export interface PlanDecisionRequest {
  decision: 'approve' | 'edit' | 'reject'
  plan_approval_token: string
  plan?:   PlanApprovalPlan | null   // required iff decision === 'edit'
  reason?: string | null             // optional, only meaningful when decision === 'reject'
}
export interface PlanDecisionResponse {
  status: 'approved' | 'edited' | 'rejected'
  execution_id: string
  plan_approval_token: string
}

export interface ExecutionTrace {
  execution_id: string
  conversation_id: string
  status:       string
  steps:        ExecutionStep[]
  created_at:   string
  updated_at:   string
}

// Lightweight status (GET /executions/{id}/status) — avoids loading full trace
// 'awaiting_step_extension' (V6.12 step-limit ask-to-continue gate) was
// missing from this union — confirmed via a live daemon run actually
// returning it, not just from reading the backend source.
export type ExecutionStatus = 'pending' | 'running' | 'awaiting_approval' | 'awaiting_plan_approval' | 'awaiting_step_extension' | 'awaiting_input' | 'awaiting_wakeup' | 'completed' | 'failed' | 'cancelled' | 'unknown'

export interface ExecutionStatusResponse {
  execution_id:    string
  status:          ExecutionStatus
  conversation_id: string
}

// Section 76 — Gap 8: provider fallback chain entry
export interface FallbackDetail {
  failed_provider:   string
  failed_model:      string
  failure_reason:    string   // "rate_limit" | "provider_down" | "invalid_model"
  fallback_provider: string
  fallback_model:    string
  fallback_index:    number   // 1-based position in chain
}

// Section 76 — Gap 9: per-tool call metrics (replaces scalar tool_calls_count)
export interface ToolCallMetric {
  tool_name:          string
  call_count:         number
  avg_latency_ms:     number | null
  failure_count:      number
  success_count:      number
  last_denial_reason: string | null   // most recent ToolPermissionDenied reason
}

export interface ExecutionMetrics {
  execution_id:       string
  duration_ms:        number | null
  prompt_tokens:      number
  completion_tokens:  number
  // Section 103 (V6.59 Phase 6) — reasoning is a SUBSET of completion and cached is a
  // SUBSET of prompt; total_tokens is prompt + completion. Never add the three together.
  reasoning_tokens?:  number
  cached_tokens?:     number   // 0 on executions recorded before this field existed
  total_tokens:       number
  total_steps:        number
  model:              string
  provider:           string
  // V5.0 — enhanced fields (B-073)
  computed_cost_usd?:  number | null
  provider_used?:      string
  model_used?:         string
  fallback_count?:     number
  // Section 75 — error detail
  termination_reason?: string | null
  error_message?:      string | null
  // Section 76 — Gaps 8–11
  fallback_details?:   FallbackDetail[]   // Gap 8: [] when no fallbacks
  tool_calls?:         ToolCallMetric[]   // Gap 9: per-tool breakdown
  subagent_calls?:     number             // Gap 10: SubagentCompleted events
  subagent_failures?:  number             // Gap 10: subagents where success=false
  started_at?:         string | null      // Gap 11: DB-persisted start time
}

// ─── Usage Metrics (Section 57 — B-073 V5.0) ─────────────────────────────────
export interface MetricsProviderBreakdown {
  provider:        string
  execution_count: number
  total_tokens:    number
  total_cost_usd:  number
}

export interface UsageSummary {
  execution_count:   number
  prompt_tokens:     number
  completion_tokens: number
  // Section 103 — subsets of completion / prompt respectively; total_tokens = prompt + completion
  reasoning_tokens?: number
  cached_tokens?:    number
  total_tokens?:     number
  // null = no priced execution in the range (unknown, not zero)
  total_cost_usd:    number | null
  // true when at least one execution in the range had no price (Ollama Cloud
  // subscription, local Ollama, or a model with no known price)
  cost_is_partial?:  boolean
  provider_breakdown: MetricsProviderBreakdown[]   // array, not a Record
}

// ─── Workspace Promote (Section 58 — B-075 V5.2 redesign) ───────────────────
// Scenario 1: attach an unlinked conversation to a project
export interface PromoteAttachResponse {
  conversation_id:  string
  project_id:       string
  scenario:         'attach'
  already_attached: boolean
  workspace_moved:  boolean
  files_moved:      number     // files put into the project folder
  // 2026-12-03 — absent when already attached. `moved` names are relative to the project folder (a folder ends with "/")
  moved?:           string[]
  renamed?:         Array<{ from: string; to: string }>
  left?:            Array<{ name: string; why: string }>
}
// Scenario 2: copy specific scratch files into the project workspace
export interface PromoteFilesResponse {
  conversation_id: string
  project_id:      string
  scenario:        'files'
  promoted:        string[]
  errors:          Array<{ file: string; error: string }>
}
export type PromoteResponse = PromoteAttachResponse | PromoteFilesResponse

// ─── Approval ────────────────────────────────────────────────
export interface ApproveRequest {
  approval_token: string
  feedback?:      string
}
export interface RejectRequest {
  approval_token: string
  reason?:        string
}

// ─── RAG ─────────────────────────────────────────────────────
export interface RAGFile {
  file_name:     string
  source?:       'rag' | 'library'   // B-066: unified file list; undefined = legacy RAG
  rag_indexed?:  boolean
  size_bytes?:   number
  file_size?:    number
  chunk_count?:  number
  ingested_at?:  string
  storage_path?: string              // absolute OS path — present in Electron, undefined in browser
}

// B-066: unified file entry from GET /rag/files (V4.32+)
export interface UnifiedFileEntry {
  filename:    string
  source:      'rag' | 'library'
  rag_indexed: boolean
  size_bytes?: number
}
export interface RAGSearchResult {
  content:   string
  score:     number
  file_name: string
  chunk_id?: string
}

// ─── Memory ──────────────────────────────────────────────────
export interface ConversationSummary {
  conversation_id: string
  summary:         string
  created_at:      string
}
export interface UserMemoryFact {
  id:          string
  fact:        string
  category?:   string
  slot_key?:   string   // V6.0 — SINGULAR_SLOT key, e.g. "user.name", "user.full_name"
  source?:     string
  confidence?: number
  created_at:  string
  updated_at:  string | null
}

// ─── User Profile (V6.0 — Section 71) ──────────────────────────────────────
export interface UserProfile {
  user_id:     string
  username:    string
  email:       string
  full_name:   string | null
  description: string | null
}

export interface UpdateProfilePayload {
  full_name?:      string | null   // omit = no change; null/"" clears the field
  preferred_name?: string | null   // maps to user.name memory slot (casual name)
  description?:    string | null   // omit = no change; null/"" clears the field
}

export interface ChangePasswordPayload {
  current_password: string
  new_password:     string   // min 8 characters
}
export interface AgentMemoryEntry {
  id:          string
  scope_key?:  string
  content:     string
  key?:        string
  entry_type?: string
  sensitive?:  boolean   // G-004 — entry visible only to user in panel; agent sees placeholder
  created_at:  string
  updated_at:  string | null
}
// Agent scope discovery (GET /memory/agent)
export interface AgentScopeInfo {
  scope_key:   string
  entry_count: number
}

// Sensitive memory grant-access (B-033)
// GET /memory/agent/{scope_key}/{entry_id}/grant-access
export interface GrantAccessStatus {
  granted:            boolean
  expires_in_seconds: number
}

export interface MemorySummary {
  chat_summaries_count: number
  user_facts_count:     number
  agent_entries_count:  number
}

// ─── MCP ─────────────────────────────────────────────────────
export interface MCPConfig {
  id:             string           // backend returns "id", not "config_id"
  name:           string
  transport:      'stdio' | 'sse' | 'http'
  enabled:        boolean
  project_id:     string | null    // V5.7 — null = global MCP (available everywhere)
  project_paused: boolean          // V5.7 — true = cascade-disabled by project pause/archive
  created_at:     string
  updated_at:     string
  // STDIO fields
  command?:       string
  args?:          string[]
  env?:           Record<string, string>
  cwd?:           string
  env_file?:      string
  // HTTP / SSE fields
  url?:           string
  headers?:       Record<string, string>
  /** ORG-01: one of EVA's defaults (only its on/off switch can change) */
  is_default?:    boolean
}
// Section 91 (M-01/M-02, V6.50) — PUT /mcp/{id} response. Distinct from
// MCPConfig (no project_id/project_paused/created_at/updated_at), plus the
// sync outcome from re-connecting when the config is left/made enabled.
export interface UpdateMCPConfigResponse {
  id:          string
  name:        string
  transport:   'stdio' | 'sse' | 'http'
  enabled:     boolean
  command?:    string | null
  args?:       string[] | null
  env?:        Record<string, string> | null
  cwd?:        string | null
  env_file?:   string | null
  url?:        string | null
  headers?:    Record<string, string> | null
  tool_count?: number | null   // null if disabled or the server was unreachable
  sync_error?: string | null   // set when tool_count is null because sync failed
}
// Section 91 — POST /mcp/seed-defaults response
export interface SeedDefaultMCPsPendingInstall {
  name:    string
  missing: string[]   // e.g. ["npx"]
}
export interface SeedDefaultMCPsResponse {
  status:                string
  mcps_seeded:            number
  mcps_skipped:           number
  mcps_pending_install:   SeedDefaultMCPsPendingInstall[]
  errors:                 string[]
}
export interface MCPHealth {
  config_id:   string           // health endpoints return config_id (= MCPConfig.id)
  name:        string
  status:      'healthy' | 'unhealthy' | 'unknown' | 'disabled' | 'project_paused'  // V5.7
  latency_ms?: number
  tool_count?: number | null
  error?:      string | null
}
export interface MCPResource {
  uri:          string
  name?:        string
  description?: string
  mime_type?:   string          // backend returns snake_case
}
export interface MCPPrompt {
  name:         string
  description?: string
  arguments?:   Record<string, unknown>
}
export interface MCPTool {
  name:          string
  description:   string | null
  input_schema:  Record<string, unknown> | null
  output_schema: Record<string, unknown> | null
}

// ─── Skills (V5.6 overhaul — multi-file, recursive tree) ────
export interface SkillInfo {
  name:           string
  description?:   string
  path?:          string                      // skill directory (V5.6+)
  allowed_tools?: string[]                    // tools bundled with skill (V5.6)
  tools?:         string[]                    // legacy alias (pre-V5.6)
  version?:       string                      // kept for display (pre-V5.6 skills)
  author?:        string
  license?:       string | null
  compatibility?: string | null
  metadata?:      Record<string, unknown>     // orchestrator skill metadata (V5.6)
  /** ORG-01: one of EVA's defaults (read-only: its files cannot be written; make a copy to change it) */
  is_default?:    boolean
  /** ORG-01: off = listed, never offered to the model */
  enabled?:       boolean
  default_id?:    string | null
}

// V5.6: recursive file tree node (GET /skills/{name}/files)
export interface SkillFileEntry {
  path:     string                            // relative to skill root, forward slashes
  type:     'file' | 'directory'
  size:     number | null                     // null for directories
  children: SkillFileEntry[] | null           // null for files; array for directories
}

export interface SkillFilesResponse {
  name:      string
  skill_dir: string                           // absolute server path — display only
  files:     SkillFileEntry[]
}

export interface SkillFileContentResponse {
  name:     string
  filepath: string
  content:  string
}

export interface SkillFileWriteResponse {
  name:              string
  filepath:          string
  size:              number
  registry_reloaded: boolean                  // true when SKILL.md was edited — refresh skill list
}

// ─── Paginated messages (B-013) ──────────────────────────────
export interface PaginatedMessagesResponse {
  messages:    Message[]
  has_more:    boolean
  next_cursor: string | null
}

// ─── RAG ingest job (B-018) ──────────────────────────────────
export interface IngestJobResponse {
  job_id:   string
  status:   'queued'
  filename: string
}
export interface IngestJobStatus {
  job_id:       string
  status:       'queued' | 'processing' | 'completed' | 'failed'
  filename:     string
  chunks_done:  number
  total_chunks: number
  error:        string | null
}

// ─── Execution list item (B-021 + B-061) ─────────────────────
export interface ExecutionSummary {
  execution_id:       string
  conversation_id:    string
  status:             ExecutionStatus
  triggered_by?:      'conversation' | 'daemon' | null   // B-061
  daemon_name?:       string | null                       // B-061
  project_id?:        string | null                       // B-061
  model_used?:        string
  provider_used?:     string
  duration_ms?:       number
  created_at:         string
  completed_at?:      string
}

// ─── Live execution summary (app-close cancellation safety) ──
// GET /executions/running — in-memory ExecutionRegistry, not the DB (a
// still-running execution has no execution_metrics row yet). Covers both
// chat and daemon executions, including ones with no open SSE connection.
// POST /executions/{id}/answer. Every question must be answered (or `dismiss: true`); `response` is a free reply instead.
export interface AnswerRequest { question_token: string; answers?: QuestionAnswers; skipped?: string[]; response?: string; dismiss?: boolean }
export interface AnswerResponse { status: 'answered' | 'dismissed'; execution_id: string; question_token: string }

export interface RunningExecutionSummary {
  // P-29 — while the run waits for the user's answer to a removal request (also `status: "awaiting_input"`), else null
  removal_token?:   string | null
  removal_plan?:    RemovalPlan | null
  // UX-03 — only while the run waits for an answer (`status: "awaiting_input"`), else null
  question_token?:  string | null
  questions?:       AskQuestion[] | null
  conversation_id: string
  execution_id:    string
  execution_mode:  string   // "conversational" | "plan_execute" | "daemon" | "subagent_background" | "background_process" (Section 90)
  status:          string
  started_at?:     string | null
  // Section 90 (V6.49 Phase 3) — only set when execution_mode === 'background_process'
  pid?:             number
  log_path?:        string
  // Added 2026-09-17 per a frontend request — the process's argv, joined
  // into a single display string server-side; full string, not truncated,
  // so any truncation/"see full command" affordance stays UI-side.
  command?:         string
  // Section 96 (V6.58 Phase 2) — only meaningful when execution_mode ===
  // 'background_process'. Default false (session-scoped): the process is
  // killed on app quit unless the user pins it via PATCH /keep-alive.
  keep_alive_on_app_shutdown?: boolean
  // Q-15 — the daemon's name on a daemon row, the agent's name on a background helper's (2026-12-03), null on the others: it does
  // not mean "daemon", `execution_mode` does. `conversation_id` of a daemon row is the daemon's own id.
  daemon_name?:     string | null
  // 2026-12-01 — only while the run waits for the user's approval (`status: "awaiting_approval"`), `null` on every other row:
  // the open question, so a client opened after the run began waiting shows it without the event. `approval_token` is the key
  // for POST /executions/{id}/approve|reject; `expires_at` is epoch seconds. The arguments and the reasons are not here: they
  // come from the run's stream (`approval_required`).
  approval_token?:  string | null
  tool_name?:       string | null
  scope?:           string | null
  expires_at?:      number | null
  purpose?:         string | null   // 2026-12-07: what the call is for (see SSEApprovalRequired.purpose)
}

// ─── Daemon execution history (B-062) ────────────────────────
export type DaemonRunStatus = 'running' | 'completed' | 'failed' | 'cancelled' | 'aborted'

// ─── One run of a daemon in detail (GET /daemons/{name}/runs/last) ─────────────────────────
// Only the last 50 runs of a daemon are kept (rows and records), and one run is answered per call. `outcome` picks which: the most
// recent run whatever happened (`any`), or the most recent one that ended that way within those 50 (why did it fail at 09:00?).
export type DaemonRunOutcome = 'any' | 'completed' | 'failed' | 'cancelled'

// A step of the run's record, in order. The fields depend on `type`: `trigger` (what started it), `model` (what the model said and
// the tools it called), `tool` (a call and its result), `note` (a script daemon's result), `error`, `approval` (a question asked
// and answered; never carries the token). Every text is clipped by the backend. A type this version does not know is kept.
export interface DaemonRunStep {
  seq:          number
  at?:          string | null
  type:         string
  text?:        string
  // model
  step?:        number
  model?:       string
  tool_calls?:  { tool: string; arguments?: unknown }[]
  tokens?:      { prompt?: number; completion?: number }
  // tool
  tool?:        string
  arguments?:   unknown
  ok?:          boolean | null
  result?:      unknown
  // approval
  event?:       'requested' | 'resolved' | string
  tool_name?:   string
  scope?:       string
  approved?:    boolean | null
  timed_out?:   boolean
  cancelled?:   boolean
  note?:        string | null
}

export interface DaemonRunDetail {
  daemon_name:         string
  execution_id:        string
  status:              'running' | 'completed' | 'failed' | 'cancelled'
  termination_reason?: string | null
  error_message?:      string | null
  duration_ms?:        number | null
  created_at?:         string | null
  completed_at?:       string | null
  model_used?:         string | null
  provider_used?:      string | null
  prompt_tokens?:      number | null
  completion_tokens?:  number | null
  execution_mode?:     'agent' | 'script'
  record_available:    boolean            // false: the run's record is gone; `steps` is empty and the fields above still answer
  steps:               DaemonRunStep[]
  truncated:           boolean            // only the first steps are here (at most 200 steps and about 24,000 characters)
  records_total:       number
}

export interface DaemonExecutionSummary {
  execution_id:        string
  status:              DaemonRunStatus
  triggered_by?:       'daemon' | null
  project_id?:         string | null
  termination_reason?: string | null
  error_message?:      string | null    // Section 75: full str(exc) text; null on success/cancel
  duration_ms?:        number | null
  created_at?:         string | null
  completed_at?:       string | null
  // Section 75: now populated for daemon runs (were always null/0 before)
  model_used?:         string | null
  provider_used?:      string | null
  prompt_tokens?:      number | null
  completion_tokens?:  number | null
  reasoning_tokens?:   number | null
}

// ─── Health (B-017) ──────────────────────────────────────────
export interface HealthReadyResponse {
  status: 'ready' | 'degraded'
  checks: {
    db:           string
    redis:        string
    vector_store: string   // V5.1: renamed from 'qdrant' (ChromaDB migration)
    worker:       string
  }
}

// ─── EVA error envelope (B-014) ──────────────────────────────
export interface EVAError {
  code:    string   // e.g. "EVA_NOT_FOUND"
  detail:  string
  fields?: Array<{ loc: string[]; msg: string; type: string }>
}

// ─── Subagents (G-003) ───────────────────────────────────────
export interface SubagentConfigRequest {
  name:                  string
  description?:          string
  system_prompt?:        string
  model?:                string
  provider?:             string
  tools?:                string[]
  max_steps?:            number
  allowed_mcp_servers?:  string[] | null   // B-053 — null = inherit all user MCP servers
  project_id?:           string            // B-056 — scope agent to a project
  enabled?:              boolean           // ORG-01 — off: never delegated to
}

export interface SubagentConfigResponse {
  id:                    string
  user_id:               string
  name:                  string
  description:           string | null
  system_prompt:         string | null
  model:                 string | null
  provider:              string | null
  tools:                 string[] | null
  max_steps:             number
  allowed_mcp_servers?:  string[] | null   // B-053
  project_id?:           string | null
  is_default:            boolean           // V5.7
  /** ORG-01: off = never delegated to (on a default, one of the settings that need no copy) */
  enabled?:              boolean
  /** ORG-01: "eva-default:agent:<name>" for one of EVA's defaults, else null */
  default_id?:           string | null
}

export interface SubagentDeleteResponse {
  status: 'deleted'
  name:   string
}

// ─── Daemons (G-008) ─────────────────────────────────────────
export type DaemonLifecycleStatus =
  | 'idle'
  | 'running'
  | 'paused'
  | 'retrying'
  | 'permanently_failed'
  | 'project_paused'     // V5.7 — daemon suspended because its project is paused

export interface DaemonConfig {
  id:                      string
  name:                    string         // slug (e.g. "daily-reporter")
  description?:            string | null
  system_prompt:           string
  trigger_message?:        string | null  // default: "You have been activated..."
  model?:                  string | null
  provider?:               string | null
  tools?:                  string[] | null  // null/[] = all tools
  max_steps:               number
  run_interval_seconds?:   number | null  // null = manual only; ≥60 for scheduled
  enabled:                 boolean
  last_run_at?:            string | null  // ISO UTC timestamp
  next_run_at?:            string | null  // ISO UTC timestamp (computed from interval)
  created_at:              string
  updated_at:              string
  // Lifecycle / retry fields
  lifecycle_status?:       DaemonLifecycleStatus
  failure_count?:          number
  last_error?:             string | null
  last_failure_at?:        string | null
  max_retries?:            number | null
  retry_on_failure?:       boolean
  retry_delay_seconds?:    number | null
  current_execution_id?:   string | null
  event_subscriptions?:    string[] | null
  project_id?:             string | null     // V5.7 — project linkage (from backend)
  // V6.38 (Section 86) — 'system' is server-reserved (auto-created daemons
  // only, e.g. a project's sync daemon); never settable via the API
  kind?:                   'standard' | 'system' | 'supervisor'
  // P-05a — 'script': every run executes a saved script with no model call (the model fields are then not used)
  execution_mode?:         'agent' | 'script'
  script_name?:            string | null
  /** runs waiting behind the one that is going (a daemon runs once at a time); webhook and event starts count too */
  queued_runs?:            number
  // Clock schedule (instead of an interval: a daemon has one or the other). The zone is always a name when a schedule is set.
  schedule_cron?:          string | null
  schedule_timezone?:      string | null
  schedule_text?:          string | null      // the schedule in words, with the zone: "At 09:00 every day (Europe/London)"
  last_run_late_seconds?:  number | null      // the last run was a catch-up: how late it started
  recent_skips?:           DaemonSkip[]       // newest last, at most 10
}
export interface DaemonSkip { at: string; slot: string; reason: 'previous_run_in_progress' | 'missed_longer_than_window' | string }

export interface SchedulePreviewRequest { schedule_cron: string; schedule_timezone?: string; count?: number }
export interface SchedulePreview {
  valid:             boolean
  error?:            string | null
  schedule_cron?:    string
  schedule_timezone?: string
  text?:             string
  next_runs:         string[]    // UTC; the real start can be up to 2 minutes later
  min_gap_seconds?:  number
}

export interface DaemonConfigRequest {
  name:                    string
  description?:            string
  system_prompt?:          string            // not used (and not sent) in script mode
  trigger_message?:        string
  model?:                  string
  provider?:               string
  tools?:                  string[]
  max_steps?:              number
  // V6.38 (Section 86) — 'system' omitted from this union deliberately: the
  // backend 422s if a client sends it. Omit the field entirely when saving
  // an existing 'system' daemon rather than sending its current kind back.
  kind?:                   'standard' | 'supervisor'
  run_interval_seconds?:   number | null
  schedule_cron?:          string | null     // send one of the two (null for the other): both is refused
  schedule_timezone?:      string | null
  enabled?:                boolean
  retry_on_failure?:       boolean
  max_retries?:            number
  retry_delay_seconds?:    number
  event_subscriptions?:    string[] | null
  project_id?:             string            // B-056 — scope daemon to a project
  // P-05a — send execution_mode again on EVERY save: a full replace, so leaving it out puts a script daemon back to 'agent'
  execution_mode?:         'agent' | 'script'
  script_name?:            string
}

// P-05a — a saved script (GET /daemon-scripts)
export interface DaemonScript {
  name:        string
  description?: string | null
  size_bytes:  number
  sha256:      string
  created_at?: string | null
  updated_at?: string | null
  used_by:     string[]          // names of the daemons that run it
  warning?:    string | null     // advisory: a line of the script looked dangerous (it is still saved)
}
export interface DaemonScriptList { scripts: DaemonScript[]; total: number; allowed_extensions: string[] }

// ─── Project Metrics (Section 70 / V6.0) ─────────────────────
export interface ProjectMetricsResponse {
  project_id:        string
  project_name:      string
  status:            string
  created_at:        string | null
  last_active_at:    string | null

  executions: {
    total:        number
    successful:   number
    failed:       number
    cancelled:    number
    success_rate: number | null
    by_trigger: {
      conversation: number
      daemon:       number
    }
  }

  tokens: {
    prompt:     number
    completion: number
    reasoning:  number
    total:      number
  }

  cost_usd:          number | null
  cost_is_partial:   boolean
  duration_total_ms: number | null

  provider_breakdown: Array<{
    provider:     string
    model:        string
    executions:   number
    total_tokens: number
    cost_usd:     number | null
  }>

  conversation_count: number
  agent_count:        number

  daemons: {
    count:               number
    healthy:             number
    degraded:            number
    failed:              number
    total_failure_count: number
    last_error:          string | null
  }

  tasks: {
    pending: number
    active:  number
    blocked: number
    done:    number
    open:    number
    total:   number
  }
}

// ─── Project sub-resources (B-056) ───────────────────────────
export interface ProjectAgent {
  id:          string
  name:        string
  description: string | null
  model:       string | null
  provider:    string | null
}

export interface ProjectDaemon {
  id:               string
  name:             string
  description:      string | null
  enabled:          boolean
  lifecycle_status: string
  last_run_at:      string | null
}

export interface DaemonWebhook {
  daemon_name:       string
  webhook_url:       string
  trigger_count:     number
  last_triggered_at: string | null
  created_at:        string
}

export interface DaemonTriggerResponse {
  triggered:    boolean
  daemon_name:  string
  execution_id: string
  note:         string
  context_used?: boolean   // true when the context typed in the monitor went into this run (a script daemon refuses context with 422)
  queued?:       boolean   // true: it waits behind the run that is going; execution_id has no status until it starts
}

export interface DaemonDeleteResponse {
  status: 'deleted'
  name:   string
}

// ─── Event stream (B-051) ────────────────────────────────────
export interface EvtDaemonCompleted {
  event:        'daemon.completed'
  daemon_name:  string
  execution_id: string
  user_id:      string
  ts:           string
  summary?:     string
}
export interface EvtDaemonFailed {
  event:        'daemon.failed'
  daemon_name:  string
  execution_id: string
  user_id:      string
  ts:           string
  error?:       string
}
export interface EvtDaemonTriggered {
  event:        'daemon.triggered'
  daemon_name:  string
  execution_id: string
  user_id:      string
  ts:           string
  trigger?:     string
  /** a run of this daemon started (manual, scheduled, webhook, event, agent, or the next one in line) */
  conversation_id?: string   // the daemon's own id
  running?:     boolean
  queued_runs?: number
  /** what started it: 'schedule' | 'manual' | 'webhook' | 'event' | 'agent' (a queued run reports how it was queued) */
  source?:      string
  /** only on a catch-up start: how late it is, in seconds */
  late_seconds?: number
  /** set by the frontend when it files the event: why it is worth a row */
  start?:       'queued' | 'scheduled'
}
// The line of runs behind a daemon changed (one joined or was dropped), or a finished run is recorded and none is next. Not a notification.
export interface EvtDaemonUpdated {
  event:        'daemon.updated'
  daemon_name:  string
  execution_id: string
  conversation_id?: string
  running:      boolean
  queued_runs:  number
  summary:      string
  user_id:      string
  ts:           string
}
export interface EvtExecutionCompleted {
  event:           'execution.completed'
  execution_id:    string
  user_id:         string
  ts:              string
  conversation_id: string
  // a background delegation's end also arrives here (and as execution.failed / execution.cancelled)
  background?:     boolean
  parent_call_id?: string | null
  lane_id?:        string | null
}
// Section 85 (P-19) — execution.failed had no type/wiring at all before this;
// shape assumed to mirror execution.completed until confirmed against a real
// payload (backend doc's generic envelope disagrees slightly — no
// conversation_id there, ts as number not string — don't trust either
// description over what actually arrives on the wire).
export interface EvtExecutionFailed {
  event:           'execution.failed'
  execution_id:    string
  user_id:         string
  ts:              string
  conversation_id: string
  error?:          string
  background?:     boolean
  parent_call_id?: string | null
  lane_id?:        string | null
  // Section 102 (V6.59 Phase 5) — a run refused at the worker because its provider/
  // model had gone stale carries the reason here as a ready-to-show sentence.
  summary?:        string
}
// Section 102 (V6.59 Phase 5) — the session's primary provider was unusable at run
// time and a fallback is answering instead. `summary` is a ready-to-show sentence;
// the saved session is NOT changed. No conversation_id on this payload — match on
// execution_id.
export interface EvtProviderFallbackPromoted {
  event:        'provider.fallback_promoted'
  execution_id: string
  user_id:      string
  daemon_name:  string | null
  summary:      string
  ts:           number
}
export interface EvtExecutionAwaitingWakeup {
  event:        'execution.awaiting_wakeup'
  execution_id: string
  user_id:      string
  daemon_name:  string | null
  summary:      string
  ts:           number
}
export interface EvtWakeupResolved {
  event:        'wakeup.resolved'
  execution_id: string   // the ORIGINAL paused execution, not the continuation
  user_id:      string
  daemon_name:  string | null
  summary:      string
  ts:           number
}
export interface EvtConversationTitled {
  event:           'conversation.titled'
  conversation_id: string
  title:           string
  user_id:         string
  ts:              number
}
// Section 90 (V6.49 Phase 3) — background_process lifecycle events, same
// envelope shape as EvtWakeupResolved. execution_id here is the process id.
export interface EvtProcessStopped {
  event:        'process.stopped'
  execution_id: string
  user_id:      string
  daemon_name:  string | null
  summary:      string
  ts:           number
}
export interface EvtProcessCrashed {
  event:        'process.crashed'
  execution_id: string
  user_id:      string
  daemon_name:  string | null
  summary:      string
  ts:           number
}
// A run is waiting for the user's answer (Q-15). Sent for every kind of run: `execution_mode` says which (never `daemon_name`:
// that is the daemon's name for a daemon run and the agent's name for a background helper, null for a chat or plan run), and `conversation_id` of a daemon run is the daemon's own id (the id of its stream). It carries the
// token and the tool but NOT the arguments: those come from the stream (`approval_required`). `expires_at` is epoch seconds.
export interface EvtExecutionAwaitingApproval {
  event:           'execution.awaiting_approval'
  execution_id:    string
  conversation_id: string
  execution_mode:  string | null
  daemon_name:     string | null
  tool_name:       string
  scope:           ApprovalScope
  approval_token:  string
  expires_at:      number | null
  note?:           string | null
  purpose?:        string | null   // 2026-12-07: what the call is for (see SSEApprovalRequired.purpose)
  summary:         string
  user_id:         string
  ts:              number
}
// The wait ended: use it to clear what was shown for the run.
export interface EvtExecutionApprovalResolved {
  event:           'execution.approval_resolved'
  execution_id:    string
  conversation_id: string
  execution_mode:  string | null
  daemon_name:     string | null
  tool_name:       string
  scope:           ApprovalScope
  approval_token:  string
  decision:        'approved' | 'rejected' | 'timed_out' | 'cancelled'
  summary:         string
  user_id:         string
  ts:              number
}
// The other two pauses of a run. The plan itself is not in the event (it is on the chat's stream); the feed is not replayed.
interface EvtPauseBase {
  execution_id:    string
  conversation_id: string
  execution_mode:  string | null
  daemon_name:     string | null   // a background helper's name, else null
  summary:         string
  user_id:         string
  ts:              number
}
export interface EvtAwaitingPlanApproval extends EvtPauseBase {
  event:               'execution.awaiting_plan_approval'
  plan_approval_token: string
  expires_at:          number | null
}
export interface EvtPlanApprovalResolved extends EvtPauseBase {
  event:               'execution.plan_approval_resolved'
  plan_approval_token: string
  decision:            'approved' | 'edited' | 'rejected' | 'timed_out' | 'cancelled'
}
export interface EvtAwaitingStepExtension extends EvtPauseBase {
  event:                'execution.awaiting_step_extension'
  step_extension_token: string
  steps_used:           number
  max_steps:            number
  extensions_used:      number
  extensions_max:       number
  // P-32: the question can be asked because of the safety ceiling (a number of tool calls in the whole task), not an ordinary limit. Then
  // steps_used / max_steps / extensions_* are the ordinary limit's numbers and mean nothing; say tool_calls_total instead.
  // Optional only so an older backend (without these) still works: read `ceiling === true`.
  ceiling?:             boolean
  tool_calls_total?:    number
  tool_call_ceiling?:   number
  expires_at:           number | null
}
export interface EvtStepExtensionResolved extends EvtPauseBase {
  event:                'execution.step_extension_resolved'
  step_extension_token: string
  decision:             'continued' | 'stopped' | 'timed_out' | 'cancelled'
  keep_going?:          boolean   // P-32: true when "keep going for this task" was the answer (the decision stays 'continued')
}
// UX-03: a chat run waits for the user's answer to a question the model asked, and the wait is over. Chat events: a daemon never asks.
export interface EvtAwaitingInput {
  event: 'execution.awaiting_input'; execution_id: string; conversation_id: string; execution_mode: string | null
  question_token: string; questions: AskQuestion[]; expires_at: number | null; summary: string; user_id: string; ts: number
}
export interface EvtInputResolved {
  event: 'execution.input_resolved'; execution_id: string; conversation_id: string; execution_mode: string | null
  question_token: string; outcome: QuestionOutcome; summary: string; user_id: string; ts: number
}
// P-29: a chat run waits for the user's answer to a request to remove its finished child chats, and the wait is over; after a removal,
// `conversations.removed` lists every chat that went, so every window drops them.
export interface EvtAwaitingRemoval {
  event: 'execution.awaiting_removal'; execution_id: string; conversation_id: string; execution_mode?: string | null
  removal_token: string; plan: RemovalPlan; expires_at: number | null; summary: string; user_id: string; ts: number
}
export interface EvtRemovalResolved {
  event: 'execution.removal_resolved'; execution_id: string; conversation_id: string; execution_mode?: string | null
  removal_token: string; outcome: RemovalOutcome; summary: string; user_id: string; ts: number
}
export interface EvtConversationsRemoved { event: 'conversations.removed'; conversation_ids: string[]; summary?: string; user_id: string; ts: number }
// P-30: a message between a parent chat and one of its children (a chat started from its task card, or a background helper it started).
// `sent`: on its way; `delivered`: taken in at the receiver's next step (`how: next_step`) or it woke the idle receiver (`how: woke`,
// `execution_id` is the new run's); `held`: the receiver was woken too many times in a row, so it waits for that chat's next turn.
export type ChatMessageState = 'sent' | 'delivered' | 'held'
export interface EvtChatMessage {
  event: 'chat.message'; execution_id: string; message_id: string; state: ChatMessageState; how: 'next_step' | 'woke' | 'next_turn'
  direction: 'to_parent' | 'to_child'; kind: 'message' | 'report'
  from_conversation_id: string; from_execution_id: string | null; from_name: string
  to_conversation_id: string; to_execution_id: string | null; to_name: string
  summary: string; user_id: string; ts: number
}
// A task card was offered by a chat, or settled (started, dismissed, withdrawn, put back by undoing a rewind). Every open window gets the
// resolution of a card another window settled. Not notifications.
export interface EvtTaskSuggested {
  event: 'task.suggested'; execution_id: string; conversation_id: string; execution_mode: string | null
  suggestion: TaskSuggestion; summary: string; user_id: string; ts: number
}
export interface EvtTaskSuggestionResolved {
  event: 'task.suggestion_resolved'; conversation_id: string; suggestion: TaskSuggestion
  outcome: 'started' | 'dismissed' | 'withdrawn' | 'reopened'; summary?: string; user_id: string; ts: number
}
// A daemon run ended as cancelled (the user rejected a tool, the approval timed out, or the user cancelled): sent instead of
// daemon.completed / daemon.failed. It is not a failure and does not count as one.
export interface EvtDaemonCancelled {
  event:         'daemon.cancelled'
  execution_id:  string
  daemon_name:   string
  cancel_reason: 'user_rejected_tool' | 'approval_timeout' | 'user' | string
  summary:       string
  user_id:       string
  ts:            number
}
// A delegation that outlives its run (background) ends here, not on the run's stream. `execution_id` is the delegation's own execution.
export interface EvtExecutionCancelled {
  event:           'execution.cancelled'
  execution_id:    string
  user_id:         string
  ts:              string
  conversation_id?: string
  parent_call_id?: string | null
  lane_id?:        string | null
  background?:     boolean
  status?:         string
}

// P-21 — the daily purge of the cleaner's trash (only when something expired). `summary` is a ready-made sentence.
export interface EvtTrashPurgeStarted  { event: 'cleanup.trash_purge_started';  items: number; bytes: number; summary: string; user_id: string; ts: number }
export interface EvtTrashPurgeFinished { event: 'cleanup.trash_purge_finished'; items: number; bytes: number; failed: number; summary: string; user_id: string; ts: number }
// ─── EVA's defaults (ORG-01) ─────────────────────────────────
export type DefaultKind = 'agent' | 'skill' | 'mcp'
/** `installed`; `deleted` (the user deleted it: it stays deleted until restored); `clash` (the user has their own item with its name, so
 *  the default is not installed); `not_synced` (not brought in yet) */
export type DefaultState = 'installed' | 'deleted' | 'clash' | 'not_synced'
export interface DefaultItem {
  id: string; kind: DefaultKind; name: string; description: string; state: DefaultState
  version: string; installed_version: string | null; settings: Record<string, unknown>
}
export interface DefaultRestoreResult { kind: DefaultKind; name: string; state: DefaultState | null; errors: string[] }
/** An update brought a default whose name the user already uses: theirs is kept and the default is not installed. */
export interface EvtDefaultsClash { event: 'defaults.clash'; items: { kind: DefaultKind; name: string }[]; summary: string; user_id: string; ts: number }

export type AppEvent =
  | EvtExecutionCancelled
  | EvtTrashPurgeStarted
  | EvtTrashPurgeFinished
  | EvtDaemonCompleted
  | EvtDaemonFailed
  | EvtDaemonTriggered
  | EvtExecutionCompleted
  | EvtExecutionFailed
  | EvtProviderFallbackPromoted
  | EvtExecutionAwaitingWakeup
  | EvtWakeupResolved
  | EvtConversationTitled
  | EvtProcessStopped
  | EvtProcessCrashed
  | EvtExecutionAwaitingApproval
  | EvtExecutionApprovalResolved
  | EvtDaemonUpdated
  | EvtAwaitingInput
  | EvtTaskSuggested
  | EvtTaskSuggestionResolved
  | EvtInputResolved
  | EvtAwaitingRemoval
  | EvtRemovalResolved
  | EvtConversationsRemoved
  | EvtChatMessage
  | EvtDefaultsClash
  | EvtAwaitingPlanApproval
  | EvtPlanApprovalResolved
  | EvtAwaitingStepExtension
  | EvtStepExtensionResolved
  | EvtDaemonCancelled

// ─── Background wakeups (P-19 / Section 84) ───────────────────
export interface WakeupSummary {
  id:                  string   // wakeup id, not the execution id
  execution_id:        string   // the paused execution
  conversation_id:     string
  conversation_title:  string | null
  reason:              string
  wake_at:             string | null
  watch_execution_id:  string | null
  watched_status:      string | null
  watch_daemon_name:   string | null
  created_at:          string | null
}

// ─── Prompt enhancer (B-055) ─────────────────────────────────
export interface PromptEnhanceRequest {
  raw_prompt: string
  context:    'conversation' | 'agent' | 'project'
}
export interface PromptEnhanceResponse {
  enhanced_prompt: string
  original_prompt: string
}

// ─── Generic API responses ────────────────────────────────────
export interface APIError {
  code?:   string   // EVA error code (B-014)
  // V6.22 (Section 82) — POST /chat, POST /prompts/enhance, PATCH /session/permissions
  // return a 424 shaped { error_code: "provider_not_configured" | "api_key_not_configured", message }
  detail:  string | { msg: string; type: string }[] | { error_code: string; message: string }
  status?: number
}
export interface PaginatedResponse<T> {
  items: T[]
  total: number
  page:  number
  size:  number
}

// ─── Attachments (B-066 / V4.32) ─────────────────────────────
export interface AttachmentResponse {
  attachment_id:   string
  attachment_type: 'file' | 'image'
  filename:        string | null
  mime_type:       string | null
  token_estimate:  number | null
  size_bytes:      number | null
  project_id:      string | null
  created_at:      string | null
  linked_conversations?: number | null   // DB-05: how many conversations use this file (0 = nothing does); only on GET /attachments
}

export type ConvAttachmentType = 'file' | 'image' | 'conversation_ref' | 'execution_ref'

export interface ConversationAttachmentResponse {
  conversation_attachment_id: string
  conversation_id:            string
  attachment_type:            ConvAttachmentType
  attachment_id:              string | null
  ref_conversation_id:        string | null
  ref_execution_id:           string | null
  message_id:                 string | null
  rag_indexed:                boolean
  rag_job_id:                 string | null
  created_at:                 string | null
}

export interface LinkAttachmentBody {
  attachment_id?:       string
  conversation_ref_id?: string
  execution_ref_id?:    string
}

// ─── Coordinator result (B-034) ──────────────────────────────────────────────
// Shape returned by the `coordinate` tool when it completes.
// All fields are optional — backend may omit any of them; render defensively.
export interface CoordinatePhaseAgentResult {
  agent_name: string
  status:     'completed' | 'failed'
  output?:    string
  error?:     string
}

export interface CoordinatePhaseDetail {
  phase:     number
  execution: 'parallel' | 'sequential' | string
  results:   CoordinatePhaseAgentResult[]
}

export interface CoordinateResult {
  goal_summary?:  string
  strategy?:      'adaptive' | 'parallel' | 'sequential' | string
  phases_run?:    number
  total_tasks?:   number
  completed?:     number
  failed?:        number
  synthesis?:     string
  phase_details?: CoordinatePhaseDetail[]
}

// ─── Deleting a conversation: the library files it used (DB-05) ───────────────
export type AttachmentDeleteChoice = 'ask' | 'delete' | 'keep'

export interface DeletePreviewFile {
  attachment_id:       string
  filename:            string | null
  attachment_type:     string
  size_bytes:          number | null
  project_id:          string | null
  shared:              boolean   // another conversation also uses it: kept whatever is sent
  other_conversations: number
}

// GET /conversations/{id}/delete-preview and /conversations/all/delete-preview
export interface DeletePreview {
  conversation_id:           string | null
  files:                     DeletePreviewFile[]
  removable_count:           number
  removable_bytes:           number
  shared_count:              number
  attachment_delete_choice:  AttachmentDeleteChoice
  /** P-29: the chats this one started for one job each (same shape as a removal request), null when it has none */
  children?:                 RemovalPlan | null
}

export interface DeleteConversationResult {
  deleted_conversation_id?: string
  deleted_conversations?:   number
  deleted_files:            number
  /** P-29: what became of the child chats, when `remove_children` was sent (null otherwise) */
  children?:                RemovalResults | null
  kept_files:               number
}

// ─── Storage and cleanup (H-01, P-21) ─────────────────────────────────────────
export interface StorageItem { id: string; name?: string | null; bytes: number; files: number; last_modified?: string | null }
export interface StorageSector {
  key:            string          // workspace | notes | uploads | knowledge | scratch | records | restore_points | sandbox | settings_data | daemon_runs
  label:          string          // written for a person
  bytes:          number
  files:          number
  items?:         number | null   // how many conversations (the per-conversation sectors)
  last_modified?: string | null
  truncated:      boolean         // the walk ran out of budget: `bytes` is a lower bound
  external:       boolean         // in the user's own folder: shown apart, never in the total
  note?:          string | null
  top:            StorageItem[]   // the biggest conversations (scratch, records, restore points)
}
export interface DiskInfo { free_bytes?: number | null; total_bytes?: number | null; floor_bytes: number; below_floor: boolean }
export interface StorageProjectLine { project_id: string; name: string; status: string; bytes: number; external_bytes: number }
export interface AccountStorage {
  total_bytes: number
  sectors:     StorageSector[]
  projects:    StorageProjectLine[]
  app:         { database_bytes?: number | null; logs_bytes?: number | null }   // shared by every user, not in the total
  truncated:   boolean
  disk:        DiskInfo
  measured_at: string
}
/** GET /projects/{id}/storage: the same sectors for one project (no list of projects, no database or logs). */
export type ProjectStorage = Omit<AccountStorage, 'projects' | 'app'> & { project_id: string }

export type ClearKind = 'scratch' | 'restore_points'
export interface ClearRequest { what: ClearKind[]; conversation_ids?: string[]; project_id?: string; older_than_days?: number }
export interface ClearKindInfo { bytes: number; files: number; last_modified?: string | null; truncated: boolean }
export interface ClearPreviewItem { conversation_id: string; name?: string | null; project_id?: string | null; scratch?: ClearKindInfo | null; restore_points?: ClearKindInfo | null }
export interface ClearPreview {
  what: ClearKind[]; items: ClearPreviewItem[]; total_bytes: number; total_files: number
  skipped_running: string[]; truncated: boolean; notes: string[]
}
export interface ClearedKindInfo { bytes_freed: number; files_removed: number; errors: string[] }
export interface ClearResult {
  cleared: { conversation_id: string; name?: string | null; scratch?: ClearedKindInfo | null; restore_points?: ClearedKindInfo | null }[]
  skipped_running: string[]; bytes_freed: number; files_removed: number; had_errors: boolean
}

export type CleanupSafety = 'safe' | 'check_first' | 'review'
export type CleanupAction = 'trash' | 'delete' | 'mixed' | 'compact'
export interface CleanupItem { id: string; title: string; detail: string; bytes: number; files: number; last_modified?: string | null }
export interface CleanupRow {
  id: string; category: string; kind: string; title: string; detail: string
  bytes: number; files: number; item_count: number
  items: CleanupItem[]; items_truncated: boolean
  last_modified?: string | null
  safety: CleanupSafety; action: CleanupAction
  trash_bytes: number; delete_bytes: number; recoverable_for_days?: number | null
  selected_by_default: boolean; truncated: boolean
}
export interface CleanupScan {
  rows: CleanupRow[]
  totals: { rows: number; bytes: number; trash_bytes: number; delete_bytes: number }
  categories: string[]; truncated: boolean; measured_at: string
}
export interface CleanupSelection { id: string; item_ids?: string[] }
export interface CleanupResultItem { id: string; item_id: string; title: string; outcome: 'trashed' | 'deleted' | 'compacted' | 'skipped' | 'failed'; bytes: number; reason: string; message: string }
export interface CleanupRun {
  results: CleanupResultItem[]
  totals: { trashed_items: number; trashed_bytes: number; deleted_items: number; deleted_bytes: number; compacted_bytes: number; skipped: number; failed: number }
  truncated: boolean
}
// `extra` (P-27, 2026-12-07): for `kind: "scratch"`, `reason` is "cleared by the model" or "expired" and `conversation_id` is the chat's id.
export interface TrashItem { id: string; kind: string; title: string; bytes: number; files: number; trashed_at: string; expires_at: string; days_left: number; extra?: { reason?: string; conversation_id?: string } | null }
export interface Trash {
  items: TrashItem[]; total_bytes: number; cap_bytes: number; kept_for_days: number
  last_purge: { at: string; items: number; bytes: number; failed: number } | null
}

// ─── Stored delegations: a subagent's thread, kept with the conversation's record or the daemon run ───────────
// GET /conversations/{id}/delegations, …/{lane_id}, and the same under /daemons/{name}/runs/{run_id}/. Every field may be missing or null: a lane
// from before this change has no parent_call_id, description or start time and `status: "unknown"`.
export interface DelegationRowApi {
  lane_id:           string
  agent_name:        string
  parent_call_id?:   string | null
  parent_delegation?: string | null
  depth?:            number | null
  provider?:         string | null
  model?:            string | null
  description?:      string | null
  background?:       boolean | null
  started_at?:       number | null          // epoch seconds
  status:            'completed' | 'failed' | 'running' | 'cancelled' | 'interrupted' | 'unknown'   // interrupted = cut off by a restart or a crash: it cannot be stopped (409)
  execution_id?:     string | null          // the delegation's own execution
  steps?:            number | null
  current_tool?:     string | null          // the tool a running delegation is in
  duration_ms?:      number | null
  tokens?:           { prompt: number; completion: number } | null
  final_text?:       string | null          // clipped (1,200 characters in the list, 2,000 in a thread)
  stop_reason?:      string | null          // what the user said when stopping it (null: none, or it is still stopping)
}
export interface DelegationListApi {
  record_available: boolean
  delegations:      DelegationRowApi[]          // a page: the newest `limit`, oldest first within the page
  total?:           number                      // all delegations of the chat, unfiltered
  next_before?:     string | null               // pass as `before` for the next (older) page; null at the end
}
export interface DelegationListQuery { status?: string; limit?: number; before?: string }

export interface DelegationStepApi {
  type:        'model' | 'tool' | 'approval' | 'error' | 'tasks' | string
  text?:       string
  tool_calls?: { tool: string; arguments?: unknown }[]
  model?:      string | null
  tokens?:     { prompt: number; completion: number } | null
  tool?:       string
  arguments?:  unknown
  ok?:         boolean | null
  result?:     unknown
}
export interface DelegationThreadApi {
  delegation: DelegationRowApi
  steps:      DelegationStepApi[]
  truncated:  boolean
  tasks:      TaskItem[] | null
}
