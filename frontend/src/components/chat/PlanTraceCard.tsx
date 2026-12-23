import { Loader2, CheckCircle2, XCircle, RefreshCw, SkipForward, CircleDashed } from 'lucide-react'
import { Badge } from '@/ui'
import InlineDisclosure from './InlineDisclosure'
import type { PlanTraceBlock, PlanTraceStepRow } from '@/store/chatStore'

interface Props {
  block: PlanTraceBlock
  /** The run's checklist is the plan's own steps (Run panel): do not list the plan's steps here again. The per-step rows with verification stay. */
  hideStepList?: boolean
  /** The answer under the plan: the goal check's message is appended to it, so it is not repeated here. */
  answerText?: string
}

function statusLabel(status: PlanTraceStepRow['status'], replaced = false): string {
  if (replaced) return 'replaced'
  switch (status) {
    case 'running':        return 'running…'
    case 'verifying':      return 'verifying…'
    case 'completed':      return 'done'
    case 'failed':         return 'failed'
    case 'replanning':     return 'replanning…'
    case 'replan_skipped': return 'skipped replan'
    case 'cancelled':      return 'cancelled'
    case 'skipped':        return 'skipped'
  }
}

function StatusIcon({ status, replaced = false }: { status: PlanTraceStepRow['status']; replaced?: boolean }) {
  const size = 10
  // A step that failed and was replaced is neither done nor a failure of the plan: neutral, like a skipped one.
  if (replaced) return <RefreshCw size={size} style={{ color: 'var(--text-3)', flexShrink: 0 }} />
  switch (status) {
    case 'running':
    case 'verifying':
      return <Loader2 size={size} className="u-spin" style={{ color: 'var(--text-3)', flexShrink: 0 }} />
    case 'completed':
      return <CheckCircle2 size={size} style={{ color: 'var(--ok)', flexShrink: 0 }} />
    case 'failed':
      return <XCircle size={size} style={{ color: 'var(--bad)', flexShrink: 0 }} />
    case 'replanning':
      return <RefreshCw size={size} className="u-spin" style={{ color: 'var(--text-3)', flexShrink: 0 }} />
    case 'replan_skipped':
    case 'skipped':
      // Neutral, not green/red — neither freshly-verified work nor a failure
      return <SkipForward size={size} style={{ color: 'var(--text-3)', flexShrink: 0 }} />
    case 'cancelled':
      return <XCircle size={size} style={{ color: 'var(--text-3)', flexShrink: 0 }} />
  }
}

const GOAL = {
  success:        { tone: 'ok',   label: 'Goal met',                   short: null },
  pending:        { tone: 'warn', label: 'Could not confirm the goal', short: 'goal not confirmed' },
  not_successful: { tone: 'bad',  label: 'Goal not met',               short: 'goal not met' },
} as const

function GoalCheck({ check, answerText }: { check: NonNullable<PlanTraceBlock['goalCheck']>; answerText: string }) {
  const g = GOAL[check.verdict]
  const message = check.verdict !== 'success' && check.message && !answerText.includes(check.message.trim()) ? check.message : null
  return (
    <div className="u-goal">
      <div><Badge tone={g.tone}>{g.label}</Badge></div>
      {message && <p className="u-goal-msg">{message}</p>}
      {check.criteria && (
        <ul className="u-goal-list" aria-label="Success criteria">
          {check.criteria.map((c, i) => (
            <li key={i}>
              {c.met === true ? <CheckCircle2 size={12} className="u-task-ok" aria-hidden /> : c.met === false ? <XCircle size={12} className="u-task-bad" aria-hidden /> : <CircleDashed size={12} className="u-task-warn" aria-hidden />}
              <span><span className="u-goal-met">{c.met === true ? 'Met' : c.met === false ? 'Not met' : 'Unknown'}</span> · {c.criterion}{c.evidence ? <span className="u-d u-block">{c.evidence}</span> : null}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

export default function PlanTraceCard({ block, hideStepList, answerText = '' }: Props) {
  const { goal, totalSteps, planSteps, steps, complete, cancelled, goalCheck } = block

  const current = steps[steps.length - 1]

  let summary: string
  if (cancelled) {
    summary = 'Plan cancelled'
  } else if (complete) {
    const parts = [`Completed plan · ${complete.stepsCompleted}/${totalSteps || steps.length} steps`]
    if (complete.stepsFailed > 0) parts.push(`${complete.stepsFailed} failed`)
    if (complete.stepsSkipped > 0) parts.push(`${complete.stepsSkipped} skipped`)
    if (complete.replanCount > 0) parts.push(`${complete.replanCount} replan${complete.replanCount > 1 ? 's' : ''}`)
    const goalShort = goalCheck ? GOAL[goalCheck.verdict].short : null
    if (goalShort) parts.push(goalShort)
    summary = parts.join(' · ')
  } else if (!current) {
    summary = 'Planning…'
  } else {
    summary = `Step ${current.index + 1}/${totalSteps || '?'}: ${current.title} · ${statusLabel(current.status)}`
  }

  const anyFailed = steps.some(s => s.status === 'failed' && !s.replaced) || (complete?.stepsFailed ?? 0) > 0
  const hasDetail = steps.length > 0 || !!planSteps || !!goalCheck

  return (
    <InlineDisclosure
      summary={summary}
      disabled={!hasDetail}
      tone={cancelled || anyFailed || goalCheck?.verdict === 'not_successful' ? 'danger' : 'default'}
    >
      <div className="flex flex-col gap-2.5">
        {goal && (
          <p style={{ margin: 0, fontSize: 'var(--fs-xs)', color: 'var(--text-3)', lineHeight: 1.5 }}>
            {goal}
          </p>
        )}

        {!hideStepList && planSteps && planSteps.length > 0 && (
          <div className="flex flex-col gap-0.5">
            {planSteps.map((s, i) => (
              // Keyed by position: after a replan, the steps of the new plan are numbered from 1 again, so an index repeats.
              <div key={i} className="text-xs" style={{ color: 'var(--text-3)', lineHeight: 1.6 }}>
                {s.index + 1}. {s.title}
                {s.tool_hint && <span style={{ fontFamily: 'var(--font-mono)' }}> · {s.tool_hint}</span>}
              </div>
            ))}
          </div>
        )}

        {steps.length > 0 && (
          <div className="flex flex-col gap-1.5">
            {steps.map((row, i) => (
              <div key={i} className="flex flex-col gap-0.5">
                <div className="flex items-center gap-1.5 text-xs" style={{ color: 'var(--text-2)' }}>
                  <StatusIcon status={row.status} replaced={row.replaced} />
                  <span style={row.status === 'skipped' ? { color: 'var(--text-3)', textDecoration: 'line-through' } : undefined}>
                    Step {row.index + 1}: {row.title}
                  </span>
                  <span style={{ color: row.status === 'failed' && !row.replaced ? 'var(--bad)' : 'var(--text-3)' }}>
                    · {statusLabel(row.status, row.replaced)}
                  </span>
                </div>
                {(row.verificationSummary || row.verificationIssues || row.replanReason || row.errorDetail) && (
                  <div style={{ marginLeft: 16, fontSize: 'var(--fs-xs)', color: 'var(--text-3)', lineHeight: 1.55 }}>
                    {row.errorDetail && <div>{row.errorDetail}</div>}
                    {row.verificationSummary && <div>{row.verificationSummary}</div>}
                    {row.verificationIssues && <div style={{ color: 'var(--bad)' }}>{row.verificationIssues}</div>}
                    {row.replanReason && <div>{row.replanReason}</div>}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}

        {goalCheck && <GoalCheck check={goalCheck} answerText={answerText} />}
      </div>
    </InlineDisclosure>
  )
}
