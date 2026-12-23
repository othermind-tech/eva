import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ScrollText, Check, X, Loader2, ChevronDown, ChevronRight } from 'lucide-react'
import { projectsApi } from '@/api/projects'
import type { PolicyProposal } from '@/api/projects'
import { policyChangeFromArgs } from '@/lib/approval'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'
import type { APIError } from '@/types/api'
import { useAlerts } from '@/ui'

// S-17 — changes to a project's policies.eva that wait for the user. The post-turn project memory and daemons
// cannot wait for an answer, so their change is saved as a proposal. This banner is the only place the user can
// see and decide it. A proposal expires after 7 days and is never applied after that.

const SOURCE_LABEL: Record<string, string> = { updater: 'Project memory', daemon: 'A daemon' }

const dateOf = (iso: string | null): string => {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString([], { month: 'short', day: 'numeric' })
}

// What the answer to an approve / reject means, by the backend's own status codes.
function decisionError(err: unknown): string {
  const status = (err as APIError | undefined)?.status
  if (status === 404) return 'This change no longer exists.'
  if (status === 409) return 'This change was already decided.'
  if (status === 410) return 'This change expired and was not applied.'
  if (isUnreachableError(err)) return "Couldn't reach the server. Check your connection and try again."
  return extractErrorDetail(err, 'Something went wrong. Try again.')
}

function ChangeText({ p }: { p: PolicyProposal }) {
  const change = policyChangeFromArgs(p.instruction)
  if (!change) return null
  return (
    <div className="text-xs" style={{ marginTop: 6, padding: '6px 8px', borderRadius: 6, background: 'var(--bg)', border: '1px solid var(--border)', color: 'var(--text-2)', lineHeight: 1.5, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
      <span style={{ color: 'var(--text-3)' }}>{change.heading}:</span>{'\n'}
      {change.was && <><span style={{ textDecoration: 'line-through', color: 'var(--text-3)' }}>{change.was}</span>{'\n'}</>}
      {change.text}
    </div>
  )
}

export default function PolicyProposalsBanner({ projectId }: { projectId: string }) {
  const queryClient = useQueryClient()
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [showHistory, setShowHistory] = useState(false)
  const [open, setOpen] = useState<string | null>(null)

  // One list for everything (newest first); the pending ones are the banner, the rest are the earlier decisions.
  const { data: all = [] } = useQuery({
    queryKey: ['policy-proposals', projectId],
    queryFn:  () => projectsApi.listPolicyProposals(projectId, 'all'),
    refetchInterval: 60_000,
    staleTime: 15_000,
  })
  const pending = all.filter(p => p.status === 'pending')

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ['policy-proposals', projectId] })
    // an approved change is now in policies.eva, and the journal has a line for the decision
    void queryClient.invalidateQueries({ queryKey: ['project-artifact', projectId] })
  }

  const { mutate: decide, variables, isPending: deciding } = useMutation({
    mutationFn: (v: { id: string; approve: boolean }) =>
      v.approve ? projectsApi.approvePolicyProposal(projectId, v.id) : projectsApi.rejectPolicyProposal(projectId, v.id),
    onSuccess: (res, v) => {
      setErrors(e => { const { [v.id]: _drop, ...rest } = e; return rest })
      // `failed`: the text the change was meant to replace is gone, so nothing was applied
      if (res.status === 'failed') {
        setErrors(e => ({ ...e, [v.id]: 'The text this change was meant to replace is no longer in the rules, so nothing was changed.' }))
      }
      refresh()
    },
    onError: (err, v) => {
      setErrors(e => ({ ...e, [v.id]: decisionError(err) }))
      // 404, 409 and 410 all mean the list is out of date
      refresh()
    },
  })

  const decided = all.filter(p => p.status !== 'pending')

  // The same fact as an alert: a decision that waits for the user. "Review" only takes you to the cards below, so the alert
  // stays until every change is approved or rejected, and it goes away when you leave the project.
  const raiseAlert = useAlerts(s => s.raise)
  const resolveAlert = useAlerts(s => s.resolve)
  const alertId = `proposals:${projectId}`
  const pendingCount = pending.length
  useEffect(() => {
    if (pendingCount === 0) { resolveAlert(alertId); return }
    raiseAlert({
      id: alertId, tone: 'warn', icon: ScrollText, group: 'decision',
      title: pendingCount === 1 ? '1 change to this project’s rules' : `${pendingCount} changes to this project’s rules`,
      text: 'waiting for your approval.',
      actions: [{ label: 'Review', onClick: () => document.getElementById(`policy-proposals-${projectId}`)?.scrollIntoView({ block: 'center', behavior: 'smooth' }) }],
    })
    return () => resolveAlert(alertId)
  }, [pendingCount, alertId, projectId, raiseAlert, resolveAlert])

  // A project that never had a proposal shows nothing at all.
  if (all.length === 0) return null

  return (
    <div id={`policy-proposals-${projectId}`} style={{ margin: '0 36px 16px', display: 'flex', flexDirection: 'column', gap: 8 }}>
      {pending.length > 0 && (
        <div role="region" aria-label="Changes waiting for approval" style={{ borderRadius: 'var(--r-ctl)', border: '1px solid color-mix(in srgb, var(--warn) 30%, transparent)', background: 'color-mix(in srgb, var(--warn) 6%, transparent)', padding: '10px 12px' }}>
          <div className="flex items-center gap-2" style={{ marginBottom: 8 }}>
            <ScrollText size={13} style={{ color: 'var(--warn)', flexShrink: 0 }} />
            <span style={{ fontSize: 'var(--fs-xs)', fontWeight: 600, color: 'var(--warn)' }}>
              {pending.length === 1 ? '1 change to this project’s rules is waiting for you' : `${pending.length} changes to this project’s rules are waiting for you`}
            </span>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {pending.map(p => {
              const busy = deciding && variables?.id === p.id
              return (
                <div key={p.id} style={{ padding: '8px 10px', borderRadius: 'var(--r-ctl)', background: 'var(--surface-1)', border: '1px solid var(--border)' }}>
                  <div className="flex items-start gap-2">
                    <div style={{ flex: 1, minWidth: 0 }}>
                      {/* the summary can run long (a whole section replaced): four lines here, all of it under "The exact change" */}
                      <p
                        title={p.summary}
                        style={{ fontSize: 'var(--fs-xs)', color: 'var(--text)', margin: 0, lineHeight: 1.45, wordBreak: 'break-word', display: '-webkit-box', WebkitLineClamp: 4, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}
                      >
                        {p.summary}
                      </p>
                      <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', margin: '3px 0 0' }}>
                        Proposed by {SOURCE_LABEL[p.source] ?? p.source}
                        {dateOf(p.expires_at) && <> · expires {dateOf(p.expires_at)}</>}
                      </p>
                    </div>
                    <div className="flex items-center gap-1.5" style={{ flexShrink: 0 }}>
                      <button
                        className="btn ghost" style={{ fontSize: 'var(--fs-xs)', padding: '3px 9px', color: 'var(--bad)' }}
                        disabled={busy} onClick={() => decide({ id: p.id, approve: false })}
                      >
                        {busy && !variables?.approve ? <Loader2 size={10} className="u-spin" /> : <X size={10} />} Reject
                      </button>
                      <button
                        className="btn primary" style={{ fontSize: 'var(--fs-xs)', padding: '3px 9px' }}
                        disabled={busy} onClick={() => decide({ id: p.id, approve: true })}
                      >
                        {busy && variables?.approve ? <Loader2 size={10} className="u-spin" /> : <Check size={10} />} Approve
                      </button>
                    </div>
                  </div>
                  <button
                    onClick={() => setOpen(o => (o === p.id ? null : p.id))}
                    className="flex items-center gap-1 text-xs" style={{ color: 'var(--text-3)', marginTop: 4 }}
                  >
                    {open === p.id ? <ChevronDown size={10} /> : <ChevronRight size={10} />} The exact change
                  </button>
                  {open === p.id && <ChangeText p={p} />}
                  {errors[p.id] && (
                    <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--bad)', margin: '6px 0 0', lineHeight: 1.45 }}>{errors[p.id]}</p>
                  )}
                </div>
              )
            })}
          </div>
        </div>
      )}

      {/* Earlier decisions */}
      {decided.length > 0 && <div>
        <button onClick={() => setShowHistory(v => !v)} className="flex items-center gap-1.5 text-xs" style={{ color: 'var(--text-3)' }}>
          {showHistory ? <ChevronDown size={11} /> : <ChevronRight size={11} />} Earlier changes to the project rules
        </button>
        {showHistory && (
          <div style={{ marginTop: 6, display: 'flex', flexDirection: 'column', gap: 4 }}>
            {decided.map(p => (
              <div key={p.id} className="flex items-start gap-2 text-xs" style={{ lineHeight: 1.5 }}>
                <span style={{
                  flexShrink: 0, minWidth: 62, textAlign: 'center', fontSize: 'var(--fs-xs)', fontWeight: 600, padding: '1px 6px', borderRadius: '999px',
                  background: p.status === 'approved' ? 'color-mix(in srgb, var(--ok) 12%, transparent)' : 'color-mix(in srgb, var(--text) 5%, transparent)',
                  color: p.status === 'approved' ? 'var(--ok)' : p.status === 'failed' ? 'var(--bad)' : 'var(--text-3)',
                }}>
                  {p.status}
                </span>
                <span style={{ color: 'var(--text-2)', wordBreak: 'break-word' }}>
                  {p.summary}
                  {p.status === 'expired' && <span style={{ color: 'var(--text-3)' }}> (expired, not applied)</span>}
                  {p.status === 'failed' && <span style={{ color: 'var(--text-3)' }}> (the text to replace was gone, nothing changed)</span>}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>}
    </div>
  )
}
