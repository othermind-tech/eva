import { useEffect, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, XCircle, Wrench, ListChecks, ChevronDown, ChevronUp, Plus, Trash2, ScrollText, ShieldAlert, OctagonAlert, RotateCcw, MessageSquare } from 'lucide-react'
import { useChatStore } from '@/store/chatStore'
import { chatApi } from '@/api/chat'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'
import { Badge, Button, Dialog, IconButton, Kbd, Textarea } from '@/ui'

export function ApprovalGate() {
  const approval         = useChatStore(s => s.approval)
  const clearApproval    = useChatStore(s => s.clearApproval)
  const activeExecId     = useChatStore(s => s.activeExecutionId)

  if (approval.status === 'idle') return null

  return (
    <>
      {/* The run the question belongs to is named in the event: a daemon run's question is answered while the screen shows something else */}
      {approval.status === 'tool' && <ToolApprovalCard event={approval.event} executionId={approval.event.execution_id || activeExecId!} onDone={clearApproval} />}
      {approval.status === 'plan' && <PlanApprovalCard event={approval.event} plan={approval.plan} executionId={approval.event.execution_id || activeExecId!} onDone={clearApproval} />}
    </>
  )
}

/** The chat's own tool question, as a card in the conversation. Rendered at the end of the
 *  message list; a daemon's or helper's question (no chat to put it in) stays a dialog (ApprovalGate). */
export function InlineToolApproval() {
  const approval     = useChatStore(s => s.approval)
  const clearApproval = useChatStore(s => s.clearApproval)
  const activeExecId = useChatStore(s => s.activeExecutionId)
  if (approval.status !== 'tool' || !approval.inline) return null
  return <ToolApprovalCard key={approval.event.approval_token} inline event={approval.event} executionId={approval.event.execution_id || activeExecId!} onDone={clearApproval} />
}

/** A shell call's command line, as it would be typed (`$ cd … && python …`), or null for any other tool. */
function commandOf(event: SSEApprovalRequired): string | null {
  const args = parseArgs(event)
  const c = args?.cmd ?? args?.command
  if (Array.isArray(c)) return c.map(x => { const t = String(x); return /\s/.test(t) ? `"${t}"` : t }).join(' ')
  return typeof c === 'string' ? c : null
}
/** The call's arguments without the `description` that is already shown as the purpose line. */
function purposeless(fields: ArgField[] | null, purpose: string | null): ArgField[] | null {
  if (!fields || !purpose) return fields
  return fields.filter(f => !(f.key === 'description' && f.text.trim() === purpose))
}
const clockOf = (epochSeconds: number) => new Date(epochSeconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

// ─── Tool Approval (also policy and protected-path approvals) ────────────────
import type { APIError, SSEApprovalRequired } from '@/types/api'
import { approvalScope, argFields, argsText, parseArgs, policyChange, protectedPath, readsOnly } from '@/lib/approval'
import type { ArgField } from '@/lib/approval'
import { useSessionStore } from '@/store/sessionStore'
import { useAskerOfRun } from '@/hooks/useDaemonApprovals'

// The call's arguments, one by one. A long value (a file's content, a script) is a scrollable box with real line breaks,
// not one line of JSON; a value the backend cut says how much is shown and how long the whole is.
function ArgList({ fields }: { fields: ArgField[] }) {
  return (
    <div className="u-args">
      {fields.map(f => (
        <div key={f.key}>
          <div className="u-arg-key">{f.key}</div>
          {f.block ? <pre className="u-codebox u-argblock">{f.text}</pre> : <p className="u-arg-line">{f.text}</p>}
          {f.total !== null && <p className="u-help u-arg-note">Only the first {f.text.length.toLocaleString()} of {f.total.toLocaleString()} characters are shown here.</p>}
        </div>
      ))}
    </div>
  )
}

// One card for the four things the backend asks about through `approval_required` (the `scope` field):
//  tool   : a tool call (as before)
//  policy : a change to the project's rules (policies.eva), S-17
//  path   : a protected file or folder, S-13; `note` says which protected pattern matched
//  risk   : a call the risk gate judged risky (S-12); `note` is the reason, ready-made, shown as it comes. It covers that
//           one call only: the card offers no "for the rest of the conversation".
// All of them are answered with the same approve / reject calls.
function ToolApprovalCard({
  event, executionId, onDone, inline = false
}: { event: SSEApprovalRequired; executionId: string; onDone: () => void; inline?: boolean }) {
  const fields = argFields(event)
  // A long argument is the thing being approved (a file's content, a whole script): show it open, not behind a link.
  // (for a helper being started again the task IS the thing being approved: open too)
  const [showArgs, setShowArgs] = useState(() => !!fields?.some(f => f.block) || approvalScope(event) === 'delegation')
  // Section 95 — approve/reject previously had no onError at all: a failed
  // request just left the gate sitting there, spinner-free, with no
  // explanation and no way forward other than reloading the app.
  const [actionError, setActionError] = useState<string | null>(null)
  const setWorkerDown = useChatStore(s => s.setWorkerDown)
  const policyMode = useSessionStore(s => s.config.policy_approval_mode)

  const scope  = approvalScope(event)
  const change = scope === 'policy' ? policyChange(event) : null
  const path   = scope === 'path' ? protectedPath(event) : null
  const args   = argsText(event)

  const title = scope === 'policy' ? 'Project Rules Change'
              : scope === 'path'   ? 'Protected File'
              : scope === 'risk'   ? 'Risky action'
              : scope === 'delegation' ? 'Start a helper again?'
              :                      'Tool Approval Required'
  // A daemon's question is answered from wherever the user is, so the card says whose it is
  const who = useAskerOfRun(event.execution_id)
  const subtitle = scope === 'policy' ? `${who} wants to change this project's rules`
                 : scope === 'path'   ? `${who} wants to ${readsOnly(event.tool_name) ? 'read' : 'change'} a protected file`
                 : scope === 'risk'   ? `${who} wants to do something that looks risky`
                 : scope === 'delegation' ? `${who} wants to start another helper after you stopped one`
                 :                      `${who} wants to call a tool`
  const HeaderIcon = scope === 'policy' ? ScrollText : scope === 'path' ? ShieldAlert : scope === 'risk' ? OctagonAlert : scope === 'delegation' ? RotateCcw : AlertTriangle

  const queryClient = useQueryClient()
  const refreshRuns = () => { void queryClient.invalidateQueries({ queryKey: ['executions-running'] }); void queryClient.invalidateQueries({ queryKey: ['daemons'] }) }

  const handleActionError = (e: unknown) => {
    // 404 "Approval token not found or already resolved": answered somewhere else, or the wait ran out (a daemon run waits at most an hour)
    if ((e as APIError | undefined)?.status === 404) {
      setActionError('This request was already answered, or the wait ran out.')
      refreshRuns()
      setTimeout(onDone, 2500)
      return
    }
    if (isUnreachableError(e)) {
      setWorkerDown(true)
      setActionError("Couldn't reach the server — check your connection and try again.")
    } else {
      setActionError(extractErrorDetail(e, 'Something went wrong. Try again.'))
    }
  }

  const { mutate: approve, isPending: approving } = useMutation({
    mutationFn: () => chatApi.approveTool(executionId, { approval_token: event.approval_token }),
    onSuccess:  () => { refreshRuns(); onDone() },
    onError:    handleActionError,
  })
  const { mutate: reject, isPending: rejecting } = useMutation({
    mutationFn: () => chatApi.rejectTool(executionId, { approval_token: event.approval_token }),
    onSuccess:  () => { refreshRuns(); onDone() },
    onError:    handleActionError,
  })

  const loading = approving || rejecting
  const tone = scope === 'path' ? 'bad' : 'warn'   // a protected file is red (it can be a credential); the rest keep the amber of a tool approval

  // Ctrl+Enter is "Allow once" (only for the card in the conversation)
  useEffect(() => {
    if (!inline) return
    const onKey = (e: KeyboardEvent) => { if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && !loading) { e.preventDefault(); setActionError(null); approve() } }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  if (inline) {
    const command = scope === 'tool' || scope === 'risk' ? commandOf(event) : null
    const ask = scope === 'policy' ? "Allow EVA to change this project's rules?"
              : scope === 'path' ? `Allow EVA to ${readsOnly(event.tool_name) ? 'read' : 'change'} a protected file?`
              : scope === 'delegation' ? 'Start a helper again?'
              : scope === 'risk' ? (command ? 'Allow EVA to run this risky command?' : `Allow EVA to use ${event.tool_name}? It looks risky.`)
              : command ? 'Allow EVA to run this command?' : `Allow EVA to use ${event.tool_name}?`
    const answerHelp = scope === 'delegation' ? 'Allow starts the helper. Not allowing it does not stop the run.'
                     : scope === 'path' ? 'Allowing lets EVA use this file for the rest of this conversation. Denying stops the run.'
                     : scope === 'policy' ? (policyMode === 'per_conversation' ? 'Allowing means EVA will not ask about this project’s rules again in this conversation. Denying stops the run.' : 'Denying stops the run.')
                     : event.tool_name === 'script_save' ? 'This script will run on its own, with no model checking it, each time a daemon uses it. Read all of it before you allow it.'
                     : null
    // the model's own reason is shown once, as its words: not again as a `description` argument of the call
    const purpose = event.purpose?.trim() || null
    const otherFields = command ? null : purposeless(fields, purpose)
    return (
      <div className="u-qp-wrap u-ap-wrap">
        <div className="u-qp-status"><span className="u-qp-pill">Needs your input</span></div>
        <section className={`u-qp u-ap${scope === 'path' ? ' u-ap-bad' : ''}`} aria-label="EVA asks for your approval">
          <div className="u-qp-head"><span className="u-qp-q">{ask}</span></div>
          <div className="u-sg-body">
            {purpose && <p className="u-ap-purpose" title="What the model says this call is for">{purpose}</p>}
            {event.description && event.description !== purpose && <p className="u-sg-desc">{event.description}</p>}
            {event.note && <p className={scope === 'risk' ? 'u-ap-why u-warn' : 'u-ap-why'}>{event.note}</p>}
            {change && (
              <div className="u-ap-change">
                <div className="u-ap-k">{change.heading}</div>
                {change.was && <p className="u-ap-was">{change.was}</p>}
                <p className="u-ap-now">{change.text}</p>
              </div>
            )}
            {scope === 'path' && path && <pre className="u-ap-cmd">{path}</pre>}
            {command !== null && <pre className="u-ap-cmd"><span className="u-ap-prompt">$ </span>{command}</pre>}
            {otherFields && otherFields.length > 0 && scope !== 'path' && !change && <ArgList fields={otherFields} />}
            {!otherFields && command === null && args && scope !== 'path' && !change && <pre className="u-ap-cmd">{args}</pre>}
            {answerHelp && <p className="u-ap-why">{answerHelp}</p>}
            {event.expires_at ? <p className="u-ap-why">Time limit: until {clockOf(event.expires_at)}.</p> : null}
            {actionError && <div className="u-inline-note u-bad" role="alert">{actionError}</div>}
          </div>
          <div className="u-qp-foot">
            <span className="u-grow" />
            <Button size="sm" onClick={() => { setActionError(null); reject() }} disabled={loading} loading={rejecting}>{scope === 'delegation' ? 'Don’t allow' : 'Deny'}</Button>
            <Button size="sm" variant="primary" onClick={() => { setActionError(null); approve() }} disabled={loading} loading={approving}>
              {scope === 'delegation' ? 'Allow' : 'Allow once'} <Kbd>Ctrl</Kbd><Kbd>↵</Kbd>
            </Button>
          </div>
        </section>
      </div>
    )
  }

  return (
    <Dialog open requireAnswer title={title} description={subtitle} icon={<HeaderIcon size={14} />} tone={tone} width={480}
      footer={<>
        {/* a helper question: "no" means only that this one call is not run, so it is not drawn as the dangerous choice */}
        <Button variant={scope === 'delegation' ? undefined : 'danger'} onClick={() => { setActionError(null); reject() }} disabled={loading} loading={rejecting}><XCircle size={14} /> {scope === 'delegation' ? 'Don’t allow' : 'Reject'}</Button>
        <span className="u-grow" />
        <Button variant="primary" onClick={() => { setActionError(null); approve() }} disabled={loading} loading={approving}><CheckCircle2 size={14} /> {scope === 'delegation' ? 'Allow' : 'Approve'}</Button>
      </>}>
      <div className="u-apd">
      {/* Why it is risky: the reason comes ready-made from the backend and starts with the level; shown as it is, not parsed */}
      {scope === 'risk' && event.note && <div className="u-inline-note u-warn u-risk" role="note"><AlertTriangle size={14} aria-hidden /><span>{event.note}</span></div>}

      {/* What it is about */}
      <div className="u-note-box" style={{ marginTop: 0 }}>
        <div className="u-row" style={{ marginBottom: 6 }}>
          <Wrench size={14} style={{ color: 'var(--neural)' }} aria-hidden />
          <b className="u-mono">{event.tool_name}</b>
          <Badge tone="warn" className="u-grow-none" style={{ marginLeft: 'auto' }}>{event.authority}</Badge>
        </div>
        {change && (
          <div>
            <div style={{ fontWeight: 600, color: 'var(--text-2)', marginBottom: 4 }}>{change.heading}</div>
            {change.was && <p style={{ margin: '0 0 6px', color: 'var(--text-3)', textDecoration: 'line-through', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>{change.was}</p>}
            <p style={{ margin: 0, color: 'var(--text)', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>{change.text}</p>
          </div>
        )}
        {scope === 'path' && path && <p className="u-mono" style={{ margin: '4px 0 0', wordBreak: 'break-all' }}>{path}</p>}
        {event.purpose?.trim() && <p className="u-ap-purpose" title="What the model says this call is for" style={{ margin: '0 0 4px' }}>{event.purpose.trim()}</p>}
        {!change && event.description && event.description !== event.purpose?.trim() && <p style={{ margin: 0 }}>{event.description}</p>}
      </div>

      {/* Why it asks (which protected pattern matched, ...) */}
      {scope !== 'risk' && event.note && <div className="u-note-box">{event.note}</div>}

      {/* What an answer means */}
      {scope === 'delegation' && !event.note && <p className="u-help u-card-help">Allow starts the helper. Not allowing it does not stop the run.</p>}
      {scope === 'risk' && <p className="u-help u-card-help">Approving lets EVA run this one call. It will ask again next time. Rejecting stops the run.</p>}
      {event.tool_name === 'script_save' && <p className="u-help u-card-help">This script will run on its own, with no model checking it, each time a daemon uses it. Read all of it before you approve.</p>}
      {scope === 'path' && <p className="u-help u-card-help">Approving lets EVA use this file for the rest of this conversation. Rejecting stops the run.</p>}
      {scope === 'policy' && (
        <p className="u-help u-card-help">
          {policyMode === 'per_conversation' ? 'Approving means EVA will not ask about this project’s rules again in this conversation. Rejecting stops the run.' : 'Rejecting stops the run.'}
        </p>
      )}

      {/* Arguments */}
      {(fields ? fields.length > 0 : !!args) && (
        <button type="button" className="u-link u-row" style={{ textDecoration: 'none', margin: '10px 0 4px' }} onClick={() => setShowArgs(v => !v)} aria-expanded={showArgs}>
          {showArgs ? <ChevronUp size={14} /> : <ChevronDown size={14} />} {showArgs ? 'Hide' : 'View'} arguments
        </button>
      )}
      {showArgs && fields && fields.length > 0 && <ArgList fields={fields} />}
      {showArgs && !fields && args && <pre className="u-mono u-argblock">{args}</pre>}
      {actionError && <div className="u-inline-note u-bad" role="alert">{actionError}</div>}
      </div>
    </Dialog>
  )
}

// ─── Plan Approval ───────────────────────────────────────────
import type { SSEPlanApprovalRequired, PlanApprovalPlan, PlanApprovalStep } from '@/types/api'

function PlanApprovalCard({
  event, plan, executionId, onDone
}: { event: SSEPlanApprovalRequired; plan: PlanApprovalPlan; executionId: string; onDone: () => void }) {

  const [editedGoal,  setEditedGoal]  = useState(plan.goal)
  const [editedSteps, setEditedSteps] = useState<PlanApprovalStep[]>(plan.steps)
  const [showReason,  setShowReason]  = useState(false)
  const [reason,      setReason]      = useState('')
  const [validationError, setValidationError] = useState<string | null>(null)

  const isDirty = editedGoal !== plan.goal || JSON.stringify(editedSteps) !== JSON.stringify(plan.steps)
  const setWorkerDown = useChatStore(s => s.setWorkerDown)

  const { mutate: decide, isPending } = useMutation({
    mutationFn: (body: import('@/types/api').PlanDecisionRequest) => chatApi.planDecision(executionId, body),
    onSuccess:  onDone,
    onError:    (e: unknown) => {
      // Section 95 — this already had a working fallback (validationError),
      // it just never distinguished "unreachable" to also flip the shared
      // banner, unlike a real 422 validation message which needs no banner.
      if (isUnreachableError(e)) setWorkerDown(true)
      setValidationError(extractErrorDetail(e, 'Could not save the plan — check the fields below.'))
    },
  })

  const approveAsIs = () => {
    setValidationError(null)
    decide({ decision: 'approve', plan_approval_token: event.plan_approval_token })
  }
  const saveEditsAndApprove = () => {
    setValidationError(null)
    decide({
      decision: 'edit',
      plan_approval_token: event.plan_approval_token,
      plan: { goal: editedGoal, steps: editedSteps.map((s, i) => ({ ...s, index: i })) },
    })
  }
  // Two ways to say no (the backend tells them apart by the reason): with a reason EVA revises the plan and asks again (a few rounds at most);
  // without one the run ends.
  const rejectPlan = () => {
    setValidationError(null)
    decide({ decision: 'reject', plan_approval_token: event.plan_approval_token, reason: null })
  }
  const askForChanges = () => {
    setValidationError(null)
    decide({ decision: 'reject', plan_approval_token: event.plan_approval_token, reason: reason.trim() })
  }

  const updateStep = (i: number, patch: Partial<PlanApprovalStep>) =>
    setEditedSteps(steps => steps.map((s, idx) => (idx === i ? { ...s, ...patch } : s)))
  const removeStep = (i: number) =>
    setEditedSteps(steps => steps.filter((_, idx) => idx !== i))
  const addStep = () =>
    setEditedSteps(steps => [...steps, { title: '', description: '' }])

  const loading = isPending

  // The plan card's layout: the goal in a shaded box, one quiet row per step, and edits typed straight
  // into the text (no box around every field). The theme's colours, overlay and the conversation's text sizes (14px, 13px for the quieter parts).
  return (
    <Dialog open requireAnswer title="Execution plan" description="Review, edit, and approve before EVA executes" icon={<ListChecks size={14} />} width={512}
      footer={<>
        <Button variant="danger" className="u-plan-btn" onClick={rejectPlan} disabled={loading}><XCircle size={14} /> Reject</Button>
        {showReason
          ? <Button className="u-plan-btn" onClick={askForChanges} disabled={loading || !reason.trim()}><MessageSquare size={14} /> Send changes</Button>
          : <Button className="u-plan-btn" onClick={() => setShowReason(true)} disabled={loading}><MessageSquare size={14} /> Ask for changes</Button>}
        {isDirty
          ? <Button variant="primary" className="u-plan-btn u-plan-main" onClick={saveEditsAndApprove} disabled={loading} loading={loading}><CheckCircle2 size={14} /> Save edits &amp; approve</Button>
          : <Button variant="primary" className="u-plan-btn u-plan-main" onClick={approveAsIs} disabled={loading} loading={loading}><CheckCircle2 size={14} /> Approve plan</Button>}
      </>}>
      <div className="u-plan">
        <p className="u-plan-hint">Click any text to change it.</p>
        <div className="u-plan-goal">
          <span className="u-plan-label">Goal</span>
          <textarea className="u-plan-input u-plan-goal-text" value={editedGoal} onChange={e => setEditedGoal(e.target.value)} rows={2} aria-label="Goal" />
        </div>

        <div className="u-plan-steps">
          {editedSteps.map((step, i) => (
            <div key={i} className="u-plan-step">
              <span className="u-plan-num">{i + 1}</span>
              <div className="u-plan-step-text">
                <input className="u-plan-input u-plan-title" value={step.title} onChange={e => updateStep(i, { title: e.target.value })} placeholder="Step title" aria-label={`Step ${i + 1} title`} />
                <textarea className="u-plan-input u-plan-desc" value={step.description ?? ''} onChange={e => updateStep(i, { description: e.target.value })} placeholder="Description (optional)" rows={1} aria-label={`Step ${i + 1} description`} />
              </div>
              <IconButton label="Remove step" onClick={() => removeStep(i)} disabled={loading}><Trash2 size={13} /></IconButton>
            </div>
          ))}
          <button type="button" className="u-plan-add" onClick={addStep} disabled={loading}><Plus size={12} /> Add step</button>
        </div>

        {validationError && <div className="u-inline-note u-bad" role="alert">{validationError}</div>}
        {showReason && (
          <div className="u-plan-changes">
            <Textarea autoFocus rows={2} value={reason} onChange={e => setReason(e.target.value)} placeholder="What should EVA change in this plan?" aria-label="What should EVA change" />
            <p className="u-plan-hint">EVA revises the plan and asks you again. Reject instead ends the run.</p>
          </div>
        )}
      </div>
    </Dialog>
  )
}
