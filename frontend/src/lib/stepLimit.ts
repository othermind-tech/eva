/**
 * The question at the backend's safety ceiling (P-32) offers "keep going for this task", which the backend answers with another full ceiling's
 * worth of tool calls. The number to show is the ceiling of the task's FIRST question: later questions carry a raised ceiling (12, then 24 ...),
 * so the page keeps the first one it sees, per task, in sessionStorage (a reload keeps it). A task first seen mid-way (another tab) would
 * show the raised number; it is the best the events allow.
 */
const key = (executionId: string) => `eva_ceiling_base:${executionId}`

/** The ceiling of this task's first question, or null when this question is not a ceiling question. Records it on first sight. */
export function ceilingBase(
  event: { execution_id: string; ceiling?: boolean; tool_call_ceiling?: number },
  storage: Pick<Storage, 'getItem' | 'setItem'> | null = typeof sessionStorage === 'undefined' ? null : sessionStorage,
): number | null {
  if (!event.ceiling || typeof event.tool_call_ceiling !== 'number' || event.tool_call_ceiling <= 0) return null
  try {
    const stored = Number(storage?.getItem(key(event.execution_id)))
    if (Number.isFinite(stored) && stored > 0) return stored
    storage?.setItem(key(event.execution_id), String(event.tool_call_ceiling))
  } catch { /* storage unavailable: the first ceiling of this question stands */ }
  return event.tool_call_ceiling
}

/** The third answer's label: "Keep going for another 300 calls" at the ceiling, "Keep going for this task" at an ordinary limit. */
export function keepGoingLabel(base: number | null): string {
  return base ? `Keep going for another ${base} calls` : 'Keep going for this task'
}
