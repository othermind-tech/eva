import type { ContentBlock, ReasoningBlock, SubagentActivityBlock, ToolCallBlock } from '@/store/chatStore'

// The work a turn does (tool calls, reasoning, delegations) is shown folded: consecutive items become one muted line that
// says what happened ("Ran 3 commands, read 2 files"), and while the run is going the last group is one live line saying what it is doing
// now, with the time. The model's own words and the answer stay open in the page; the work behind them opens with a click.

export type Member = ToolCallBlock | ReasoningBlock | SubagentActivityBlock

export type RenderItem =
  | { type: 'block'; block: ContentBlock; idx: number }
  | { type: 'group'; key: string; members: { block: Member; idx: number }[] }

/** Calls with a card of their own (or that are never drawn): they are not part of a group, and never split one. */
const NEVER_DRAWN = new Set(['ask_user', 'remove_children', 'suggest_task', 'withdraw_task_suggestion'])

/**
 * Splits a turn's blocks into things drawn as they are and groups of work. A group is a run of consecutive tool calls, reasoning and
 * delegations; text, a plan, a question, an error and the like end it. Calls that are never drawn (a question, a task card, a hidden checklist)
 * are left out and do not end it. `coordinate` has its own card, so it ends a group.
 */
export function groupBlocks(blocks: ContentBlock[], opts: { hasChecklist?: boolean } = {}): RenderItem[] {
  const items: RenderItem[] = []
  let group: { block: Member; idx: number }[] | null = null
  blocks.forEach((block, idx) => {
    if (block.kind === 'tool_call' && (NEVER_DRAWN.has(block.tool_name) || (block.tool_name === 'task_list' && opts.hasChecklist))) return
    const groupable = block.kind === 'reasoning' || block.kind === 'subagent_activity' || (block.kind === 'tool_call' && block.tool_name !== 'coordinate')
    if (groupable) {
      if (!group) { group = []; items.push({ type: 'group', key: `g${idx}`, members: group }) }
      group.push({ block: block as Member, idx })
    } else {
      group = null
      items.push({ type: 'block', block, idx })
    }
  })
  return items
}

/**
 * A call that failed. The stream flags only some (`is_error`); most tools answer `ok: true` with an `error` inside their result ("File not found",
 * "cmd must be a non-empty list of strings"), so that is a failure too.
 */
export function callFailed(b: ToolCallBlock): boolean {
  if (b.is_error) return true
  const r = b.result
  if (r && typeof r === 'object') {
    const o = r as Record<string, unknown>
    if (o.ok === false || typeof o.error === 'string') return true
    const inner = o.result
    if (inner && typeof inner === 'object' && typeof (inner as Record<string, unknown>).error === 'string') return true
  }
  return false
}

// ── words ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────

/** The first `n` words of a text (its first non-empty line), with an ellipsis when cut. Markdown marks are dropped. */
export function firstWords(text: string, n: number): string {
  const line = (text.split('\n').map(l => l.replace(/[*_`#>]+/g, '').trim()).find(l => l.length > 0)) ?? ''
  const words = line.split(/\s+/).filter(Boolean)
  return words.length > n ? `${words.slice(0, n).join(' ')}…` : words.join(' ')
}

const str = (v: unknown): string | null => (typeof v === 'string' && v.trim() ? v.trim() : null)

const pathOf = (input: Record<string, unknown> | undefined): string | null =>
  str(input?.path) ?? str(input?.file_path) ?? str(input?.filepath) ?? str(input?.name) ?? null

const base = (p: string): string => p.split(/[\\/]/).filter(Boolean).pop() ?? p

const spaced = (name: string): string => name.replace(/_/g, ' ')

type Cat = 'read' | 'search' | 'write' | 'edit' | 'config' | 'delete' | 'shell' | 'web' | 'http' | 'memory' | 'git' | 'delegate' | 'message' | 'lookup' | 'other'

const CATS: Record<string, Cat> = {
  read_file: 'read', read_file_range: 'read', stat_file: 'read', script_read: 'read', project_artifact_read: 'read', conversation_read: 'read',
  find_files: 'search', search_files: 'search', list_files: 'search', conversation_search: 'search', conversation_list: 'search', rag_retrieve: 'search', script_list: 'search',
  write_file: 'write', script_save: 'write', project_artifact_write: 'write',
  edit_file: 'edit',
  create_daemon_config: 'config', create_subagent_config: 'config', edit_daemon_config: 'config', edit_subagent_config: 'config',
  delete_daemon_config: 'config', delete_subagent_config: 'config',
  delete_file: 'delete', script_delete: 'delete',
  shell: 'shell', background_process: 'shell',
  web_search: 'web', http_get: 'http', http_post: 'http',
  memory_recall: 'memory', memory_store: 'memory', memory_forget: 'memory',
  delegate_to_agent: 'delegate', parallel_delegate: 'delegate',
  message_parent: 'message', message_child: 'message', send_agent_message: 'message', read_agent_messages: 'message',
  describe_tool: 'lookup',
}

const catOf = (name: string): Cat => CATS[name] ?? (name.startsWith('git_') ? 'git' : 'other')

// ── the line of a finished group ────────────────────────────────────────────────────────────────────────────────────────────────────

const plural = (n: number, one: string, many = `${one}s`): string => `${n} ${n === 1 ? one : many}`

/** "Ran 3 commands, read 2 files": what a group did, in the order it first did it. `failed` counts calls (and delegations) that ended in error. */
export function summarizeGroup(members: { block: Member }[]): { text: string; failed: number } {
  const order: Cat[] = []
  const calls: Record<string, ToolCallBlock[]> = {}
  const agents = new Set<string>()
  let failed = 0
  let sawReasoning = false
  for (const { block } of members) {
    if (block.kind === 'reasoning') { sawReasoning = true; continue }
    if (block.kind === 'subagent_activity') {
      agents.add(block.agentName)
      if (block.status === 'failed') failed++
      if (!order.includes('delegate')) order.push('delegate')
      continue
    }
    const cat = catOf(block.tool_name)
    if (cat === 'delegate') {
      const a = str(block.tool_input?.agent_name)
      if (a) agents.add(a)
    }
    if (callFailed(block)) failed++
    if (!order.includes(cat)) order.push(cat)
    ;(calls[cat] ||= []).push(block)
  }

  const phrases: string[] = []
  const nonLookup = order.filter(c => c !== 'lookup')
  for (const cat of nonLookup.length > 0 ? nonLookup : order) {
    const list = calls[cat] ?? []
    const n = list.length
    const one = n === 1 ? pathOf(list[0].tool_input) : null
    switch (cat) {
      case 'read':     phrases.push(one ? `Read ${base(one)}` : `Read ${plural(n, 'file')}`); break
      case 'search':   phrases.push('Searched files'); break
      case 'write':    phrases.push(one ? `Wrote ${base(one)}` : `Wrote ${plural(n, 'file')}`); break
      case 'edit':     phrases.push(one ? `Edited ${base(one)}` : `Edited ${plural(n, 'file')}`); break
      case 'config':   phrases.push('Changed agent or daemon settings'); break
      case 'delete':   phrases.push(n === 1 ? 'Deleted a file' : `Deleted ${plural(n, 'file')}`); break
      case 'shell':    phrases.push(n === 1 ? 'Ran a command' : `Ran ${plural(n, 'command')}`); break
      case 'web':      phrases.push(n === 1 ? 'Searched the web' : `Searched the web ${n} times`); break
      case 'http':     phrases.push(n === 1 ? 'Made a web request' : `Made ${plural(n, 'web request')}`); break
      case 'memory':   phrases.push('Used memory'); break
      case 'git':      phrases.push('Used git'); break
      case 'message':  phrases.push(n === 1 ? 'Sent a message' : `Sent ${plural(n, 'message')}`); break
      case 'lookup':   phrases.push('Looked up tools'); break
      case 'delegate': {
        const names = [...agents]
        phrases.push(names.length === 1 ? `Delegated to ${names[0]}` : names.length > 1 ? `Delegated to ${names.length} agents` : 'Delegated work')
        break
      }
      default: {
        const names = [...new Set(list.map(b => b.tool_name))]
        phrases.push(names.length === 1 ? `Used ${spaced(names[0])}` : `Used ${plural(n, 'tool')}`)
      }
    }
  }
  if (phrases.length === 0) phrases.push(sawReasoning ? 'Reasoned' : 'Worked')
  const text = phrases.map((p, i) => (i === 0 ? p : p.charAt(0).toLowerCase() + p.slice(1))).join(', ')
  return { text, failed }
}

// ── the live line ───────────────────────────────────────────────────────────────────────────────────────────────────────────────────

/** What a running call is doing, in the present tense: the model's own words where the call carries them, else built from the tool and its arguments. */
export function toolPhrase(name: string, input: Record<string, unknown> | undefined): string {
  const cat = catOf(name)
  const path = pathOf(input)
  switch (cat) {
    case 'shell':    return str(input?.description) ? firstWords(str(input?.description)!, 10) : 'Running a command'
    case 'delegate': {
      const a = str(input?.agent_name)
      return name === 'parallel_delegate' ? 'Delegating to several agents' : a ? `Delegating to ${a}` : 'Delegating work'
    }
    case 'read':     return path ? `Reading ${base(path)}` : 'Reading a file'
    case 'write':    return path ? `Writing ${base(path)}` : 'Writing a file'
    case 'edit':     return path ? `Editing ${base(path)}` : 'Editing a file'
    case 'delete':   return path ? `Deleting ${base(path)}` : 'Deleting a file'
    case 'search':   return 'Searching files'
    case 'web': {
      const q = str(input?.query)
      return q ? `Searching the web for ${firstWords(q, 6)}` : 'Searching the web'
    }
    case 'http':     return 'Making a web request'
    case 'memory':   return 'Using memory'
    case 'git':      return 'Using git'
    case 'message':  return 'Sending a message'
    case 'config':   return 'Changing agent or daemon settings'
    case 'lookup':   return 'Preparing a tool'
    default:         return `Using ${spaced(name)}`
  }
}

/** The live line of the group the run is working in now. Reasoning gives its own first words; a running call says what it does; between calls it shows what the group has done so far. */
export function liveLabel(members: { block: Member }[]): string {
  const last = members[members.length - 1]?.block
  if (!last) return 'Working…'
  if (last.kind === 'reasoning') return firstWords(last.content, 9) || 'Thinking…'
  if (last.kind === 'subagent_activity') return last.status === 'running' ? `${last.agentName} is working` : 'Thinking…'
  // a running call says what it does; between calls the line keeps what the group has done so far (local tools finish in milliseconds, so "Thinking…" there was most of the time)
  return last.result === undefined ? toolPhrase(last.tool_name, last.tool_input) : summarizeGroup(members).text
}

/** When the group began (the earliest start any member knows), or null for a turn read back from history. */
export function groupStart(members: { block: Member }[]): number | null {
  const times = members.map(({ block }) => (block.kind === 'subagent_activity' ? block.startedAt : block.at)).filter((t): t is number => typeof t === 'number')
  return times.length > 0 ? Math.min(...times) : null
}

/** "8s", "1m 12s". */
export function fmtElapsed(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000))
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`
}
