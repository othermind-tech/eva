import type { DaemonExecutionSummary } from '@/types/api'

// A daemon run can end as cancelled for three reasons (Q-15): the user rejected a tool, nobody answered the approval in time, or the
// user cancelled the run. It is not a failure: the daemon's failure count is unchanged, nothing is retried, and the daemon keeps its
// schedule. So a cancelled run is shown in the warning tone with the sentence the backend wrote, never as an error.

const REASON: Record<string, string> = {
  ApprovalRejected: 'You rejected a request',
  ApprovalTimeout: 'Nobody answered in time',
  Cancelled: 'Cancelled by you',
}

/** The words for a cancelled run: the backend's sentence when there is one (it names the tool), else the reason in plain words. */
export function terminationText(run: Pick<DaemonExecutionSummary, 'termination_reason' | 'error_message'>): string {
  if (run.error_message) return run.error_message
  return (run.termination_reason && REASON[run.termination_reason]) || 'The run was cancelled.'
}

/** The short label for the reason chip of a cancelled run. */
export function terminationLabel(reason: string | null | undefined): string | null {
  return reason ? (REASON[reason] ?? reason) : null
}

// ── The steps of one run (GET /daemons/{name}/runs/last) ────────────────────────────────────────────────────────────────────────

/** A value of a step (a tool's arguments or result) as text: a string as it is, anything else as indented JSON. */
export function asText(v: unknown): string {
  if (v === null || v === undefined) return ''
  if (typeof v === 'string') return v
  try { return JSON.stringify(v, null, 2) ?? '' } catch { return String(v) }
}

/** The arguments of a call on one line for a header: `path: daily.txt, content: hello`, cut at `max` characters. */
export function argsPreview(args: unknown, max = 90): string {
  let s: string
  if (args && typeof args === 'object' && !Array.isArray(args)) {
    s = Object.entries(args as Record<string, unknown>).map(([k, v]) => `${k}: ${typeof v === 'string' ? v : JSON.stringify(v)}`).join(', ')
  } else {
    s = typeof args === 'string' ? args : (JSON.stringify(args) ?? '')
  }
  s = s.replace(/\s+/g, ' ').trim()
  return s.length > max ? `${s.slice(0, max - 1)}…` : s
}

/** One sentence for an approval step of the run's record. */
export function approvalLine(step: { event?: string; tool_name?: string; scope?: string; approved?: boolean | null; timed_out?: boolean; cancelled?: boolean }): string {
  const tool = step.tool_name ?? 'a tool'
  if (step.event === 'requested') return `Asked for approval to use ${tool}${step.scope === 'risk' ? ' (looked risky)' : ''}`
  if (step.timed_out) return `Nobody answered in time for ${tool}`
  if (step.cancelled) return `Cancelled while waiting for approval of ${tool}`
  if (step.approved === true) return `You approved ${tool}`
  if (step.approved === false) return `You rejected ${tool}`
  return `The approval of ${tool} ended`
}
