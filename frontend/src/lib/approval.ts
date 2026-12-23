import type { ApprovalScope, SSEApprovalRequired } from '@/types/api'

// Helpers for the approval prompt (ApprovalGate). The backend's `approval_required` event carries the call's
// arguments as `args_preview`: compact JSON, sensitive keys redacted, long values cut.

export function approvalScope(event: SSEApprovalRequired): ApprovalScope {
  return event.scope === 'policy' || event.scope === 'path' || event.scope === 'risk' || event.scope === 'delegation' ? event.scope : 'tool'
}

// The arguments as an object, or null when there is no preview or it is not a JSON object.
export function parseArgs(event: SSEApprovalRequired): Record<string, unknown> | null {
  if (event.tool_input && Object.keys(event.tool_input).length > 0) return event.tool_input
  if (!event.args_preview) return null
  try {
    const v: unknown = JSON.parse(event.args_preview)
    return v !== null && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : null
  } catch { return null }
}

// The arguments for the "View arguments" box: pretty JSON when it parses, else the preview text as it came.
export function argsText(event: SSEApprovalRequired): string {
  const args = parseArgs(event)
  if (args) return JSON.stringify(args, null, 2)
  return event.args_preview ?? ''
}

// One argument of the call, ready to show. A string is shown as it is (the JSON line breaks `\n` are real line breaks
// here, so a script or a file reads as lines); anything else as indented JSON. `block` = long or several lines: it gets
// a scrollable box instead of a line. `total` is set when the backend cut the value ("…<truncated, 12000 characters in
// all>"): the marker is taken off the text and the full length is kept for the notice.
export interface ArgField { key: string; text: string; block: boolean; total: number | null }

const TRUNCATED = /…<truncated, ([\d,.]+) characters in all>\s*$/
const BLOCK_MIN = 80

export function argFields(event: SSEApprovalRequired): ArgField[] | null {
  const args = parseArgs(event)
  if (!args) return null
  return Object.entries(args).map(([key, v]) => {
    let text = typeof v === 'string' ? v : JSON.stringify(v, null, 2) ?? ''
    let total: number | null = null
    if (typeof v === 'string') {
      const m = TRUNCATED.exec(text)
      if (m) { total = Number(m[1].replace(/[,.]/g, '')); text = text.slice(0, m.index) }
    }
    return { key, text, block: text.includes('\n') || text.length > BLOCK_MIN, total }
  })
}

const str = (v: unknown): string | null => (typeof v === 'string' && v.trim() !== '' ? v : null)

// A change to a project's policies.eva, as one readable block (project_artifact_write with file "policies"):
// append / replace_section carry `content`; edit carries old_string and new_string.
export interface PolicyChange { heading: string; text: string; was?: string }

export function policyChange(event: SSEApprovalRequired): PolicyChange | null {
  const a = parseArgs(event)
  return a ? policyChangeFromArgs(a) : null
}

// The same, from the arguments (a policy proposal's `instruction` has the same fields).
export function policyChangeFromArgs(a: Record<string, unknown>): PolicyChange | null {
  const action = str(a.action)?.toLowerCase()
  const content = str(a.content)
  if (action === 'append' && content) return { heading: 'Add to the rules', text: content }
  if (action === 'replace_section' && content) {
    return { heading: `Replace the ${str(a.section) ?? 'POLICIES'} section with`, text: content }
  }
  if (action === 'edit' && str(a.new_string) !== null) {
    return { heading: 'Change a rule', text: String(a.new_string), was: str(a.old_string) ?? undefined }
  }
  return null
}

// The path a protected-file approval is about: the first path-like argument that holds a string.
const PATH_KEYS = ['path', 'file_path', 'filepath', 'directory', 'dir', 'root', 'source', 'src', 'destination', 'dst', 'target']
export function protectedPath(event: SSEApprovalRequired): string | null {
  const a = parseArgs(event)
  if (!a) return null
  for (const k of PATH_KEYS) { const v = str(a[k]); if (v) return v }
  return null
}

// Whether the file tool only looks (read / search / list / stat) or changes something, for "read" vs "change".
export function readsOnly(toolName: string): boolean {
  return /^(read|search|find|list|stat|get|grep|glob)/i.test(toolName)
}
