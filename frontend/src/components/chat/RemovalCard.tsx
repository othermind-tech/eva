import { useEffect, useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Trash2 } from 'lucide-react'
import { executionsApi } from '@/api/executions'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'
import { formatBytes } from '@/lib/utils'
import { plural, removalSummary } from '@/lib/removal'
import { openRemoval, useChatStore, type RemovalBlock } from '@/store/chatStore'
import type { APIError, RemovalChat, RemovalPlan, RemovalSetUp } from '@/types/api'
import { Button, Dialog } from '@/ui'

// P-29 — the model asks to remove child chats (chats started for one job, from a task card) once their work is in. Cleanup, not undo: the
// chats go to the trash (or are deleted permanently when too large for it) with their scratch, their running processes and what they set
// up for the job; what they produced stays. The run waits in every approval mode; "Keep them" or no answer does not end it.
// Laid out like the delete dialog (same lists and ticks). Everything is checked again by the server when the user answers.

const clockOf = (epochSeconds: number) => new Date(epochSeconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

/** The chats that stay: a kept or running chat keeps everything below it. */
function keptIds(chats: RemovalChat[], unticked: Set<string>): Set<string> {
  const kept = new Set<string>()
  for (const c of chats) {   // parents come before children
    if (unticked.has(c.id) || c.skip === 'running' || (c.parent_id !== null && kept.has(c.parent_id))) kept.add(c.id)
  }
  return kept
}

function setUpText(s: RemovalSetUp): string {
  const what = s.kind === 'daemon' ? 'daemon' : 'agent'
  return s.action === 'delete' ? `Delete the ${what} “${s.name}”` : `Put back the ${what} “${s.name}”${s.detail ? `: ${s.detail}` : ''}`
}

/**
 * The choices over a plan of child chats (P-29): which chats go (unticking one keeps it and everything below it), which set-up items are
 * undone, which library files are deleted. Shared by the removal dialog and the delete dialog's "Child chats" section.
 */
function useChildrenChoice(plan: RemovalPlan, disabled: boolean) {
  const [unticked, setUnticked] = useState<Set<string>>(new Set())                                           // chats the user keeps
  const [setUp, setSetUp] = useState<Set<string>>(() => new Set(plan.set_up.filter(s => s.default && !s.flag).map(s => s.id)))
  const [files, setFiles] = useState<Set<string>>(new Set())                                                 // as the delete dialog: unticked
  const busy = disabled ? 'busy' : null

  const kept = useMemo(() => keptIds(plan.chats, unticked), [plan.chats, unticked])
  const going = plan.chats.filter(c => !kept.has(c.id))
  const goingBytes = going.reduce((n, c) => n + c.bytes, 0)
  const goingDeleted = going.filter(c => c.destination === 'deleted').length
  const keptChat = (id: string | null) => id !== null && kept.has(id)
  const toggle = (set: Set<string>, id: string) => { const n = new Set(set); if (n.has(id)) n.delete(id); else n.add(id); return n }
  const removableFiles = plan.library_files.filter(f => f.removable)

  const answer = {
    remove_set_up: [...setUp].filter(id => !keptChat(plan.set_up.find(s => s.id === id)?.chat_id ?? null)),
    delete_attachment_ids: [...files],
    keep_chats: plan.chats.filter(c => unticked.has(c.id) && !keptChat(c.parent_id)).map(c => c.id),
  }
  const summary = going.length === 0 ? 'Nothing is chosen: every chat is kept.'
    : `${plural(going.length, 'chat')}, ${formatBytes(goingBytes)}: ${goingDeleted === 0 ? `to the trash, where ${going.length === 1 ? 'it' : 'they'} can be restored for ${plan.trash_days} days` : goingDeleted === going.length ? 'deleted permanently (too large for the trash)' : `${going.length - goingDeleted} to the trash (restorable for ${plan.trash_days} days), ${goingDeleted} deleted permanently`}.`

  const sections = (
    <>
        <div className="u-del-head"><b>Chats</b><span className="u-grow" /><span className="u-help">Untick one to keep it, with the chats below it.</span></div>
        <div className="u-del-list">
          {plan.chats.map(c => {
            const running = c.skip === 'running'
            const underKept = keptChat(c.parent_id)
            const off = running || underKept
            return (
              <label key={c.id} className={`u-chk u-rm-chat${off ? ' u-rm-off' : ''}`} style={{ paddingLeft: 4 + (Math.max(1, c.depth) - 1) * 20 }}>
                <input type="checkbox" checked={!kept.has(c.id)} disabled={off || busy !== null} onChange={() => setUnticked(u => toggle(u, c.id))} />
                <span className="u-grow u-del-name">{c.title || 'Untitled chat'}</span>
                <span className={`u-help${c.destination === 'deleted' && !kept.has(c.id) ? ' u-bad' : ''}`}>
                  {running ? 'Running now, left as it is'
                    : underKept ? 'Kept with the chat above'
                    : kept.has(c.id) ? 'Kept'
                    : `${formatBytes(c.bytes)} · ${c.destination === 'deleted' ? 'deleted permanently' : 'to the trash'}`}
                </span>
              </label>
            )
          })}
        </div>

        {plan.processes.length > 0 && (
          <>
            <div className="u-del-head"><b>Running processes</b><span className="u-grow" /><span className="u-help">Stopped first</span></div>
            <div className="u-del-list">
              {plan.processes.map(p => (
                <div key={p.id} className={`u-chk${keptChat(p.chat_id) ? ' u-rm-off' : ''}`}>
                  <span className="u-grow u-rm-cmd">{p.command}</span>
                  <span className="u-help">{keptChat(p.chat_id) ? 'Kept with its chat' : p.chat_title || ''}</span>
                </div>
              ))}
            </div>
          </>
        )}

        {plan.set_up.length > 0 && (
          <>
            <div className="u-del-head"><b>What these chats set up</b></div>
            <div className="u-del-list">
              {plan.set_up.map(s => {
                const off = keptChat(s.chat_id)
                return (
                  <label key={s.id} className={`u-chk u-rm-setup${off ? ' u-rm-off' : ''}`}>
                    <input type="checkbox" checked={!off && setUp.has(s.id)} disabled={off || busy !== null} onChange={() => setSetUp(v => toggle(v, s.id))} />
                    <span className="u-grow">
                      <span className="u-rm-name u-block">{setUpText(s)}</span>
                      {off ? <span className="u-help u-block">Kept with its chat</span>
                        : s.flag && <span className="u-help u-block u-warn">{s.flag_note || (s.flag === 'changed_since' ? 'Changed since this chat set it up.' : s.flag === 'in_use' ? 'It ran after this chat finished, so something may rely on it.' : 'EVA cannot tell whether something else uses it.')}</span>}
                    </span>
                  </label>
                )
              })}
            </div>
          </>
        )}

        {plan.library_files.length > 0 && (
          <>
            <div className="u-del-head">
              <b>Files only these chats use</b>
              <span className="u-grow" />
              {removableFiles.length > 0 && <button type="button" className="u-link" onClick={() => setFiles(files.size === removableFiles.length ? new Set() : new Set(removableFiles.map(f => f.attachment_id)))}>{files.size === removableFiles.length ? 'Select none' : 'Select all'}</button>}
            </div>
            <div className="u-del-list">
              {plan.library_files.map(f => (
                <label key={f.attachment_id} className={`u-chk${f.removable ? '' : ' u-rm-off'}`}>
                  <input type="checkbox" checked={files.has(f.attachment_id)} disabled={!f.removable || busy !== null} onChange={() => setFiles(v => toggle(v, f.attachment_id))} />
                  <span className="u-grow u-del-name">{f.name || 'Unnamed file'}</span>
                  <span className="u-help">{f.removable ? formatBytes(f.bytes) : 'also used elsewhere'}</span>
                </label>
              ))}
            </div>
            <p className="u-help">{files.size > 0 ? `${plural(files.size, 'file')} will be deleted from your file library.` : 'None chosen: the files stay in your file library.'}</p>
          </>
        )}

    </>
  )
  return { going, answer, summary, sections }
}

/** The delete dialog's "Child chats" section: the same choices, reported upwards as they change. */
export function ChildrenPicker({ plan, disabled, onChange }: { plan: RemovalPlan; disabled: boolean; onChange: (c: { going: number; answer: { remove_set_up: string[]; delete_attachment_ids: string[]; keep_chats: string[] } }) => void }) {
  const choice = useChildrenChoice(plan, disabled)
  const key = JSON.stringify(choice.answer)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { onChange({ going: choice.going.length, answer: choice.answer }) }, [key, choice.going.length])
  return <div className="u-rm">{choice.sections}<p className="u-help">{choice.summary}</p></div>
}

/** The open request of the active chat, as a dialog. Mounted once in the message list. */
export function RemovalDialog() {
  const messages = useChatStore(s => s.messages)
  const block = openRemoval(messages)
  if (!block || !block.plan || !block.token || !block.executionId) return null
  return <RemovalForm key={block.token} block={block} plan={block.plan} token={block.token} executionId={block.executionId} />
}

function RemovalForm({ block, plan, token, executionId }: { block: RemovalBlock; plan: RemovalPlan; token: string; executionId: string }) {
  const qc = useQueryClient()
  const resolveRemoval = useChatStore(s => s.resolveRemoval)
  const [busy, setBusy] = useState<'remove' | 'keep' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const choice = useChildrenChoice(plan, busy !== null)
  const going = choice.going

  const send = async (approve: boolean) => {
    setBusy(approve ? 'remove' : 'keep'); setError(null)
    try {
      await executionsApi.removal(executionId, approve
        ? {
            removal_token: token, approve: true,
            ...choice.answer,
          }
        : { removal_token: token, approve: false })
      // the stream's `removal_resolved` brings the results; until then the dialog closes on the answer
      resolveRemoval(token, approve ? 'removed' : 'declined')
      void qc.invalidateQueries({ queryKey: ['executions-running'] })
    } catch (e) {
      const status = (e as APIError | undefined)?.status
      if (status === 404) { resolveRemoval(token, 'timed_out'); void qc.invalidateQueries({ queryKey: ['executions-running'] }) }
      else setError(isUnreachableError(e) ? "Couldn't reach the server. Check your connection and try again." : extractErrorDetail(e, 'Could not send your answer. Try again.'))
    } finally { setBusy(null) }
  }

  const removeLabel = going.length === 0 ? 'Remove' : `Remove ${plural(going.length, 'chat')}`
  return (
    <Dialog open requireAnswer tone="bad" icon={<Trash2 size={14} />} width={520}
      title={plan.totals.chats === 1 ? 'Remove a finished chat?' : 'Remove finished chats?'}
      description="EVA started these chats for one job each. What they produced stays."
      footer={<>
        <Button onClick={() => { void send(false) }} disabled={busy !== null} loading={busy === 'keep'}>Keep them</Button>
        <span className="u-grow" />
        <Button variant="danger" onClick={() => { void send(true) }} disabled={busy !== null || going.length === 0} loading={busy === 'remove'}>
          <Trash2 size={14} /> {removeLabel}
        </Button>
      </>}>
      <div className="u-rm">
        {plan.reason && <p className="u-lead">{plan.reason}</p>}

        {choice.sections}

        <p className="u-help">
          {choice.summary}
          {block.expiresAt ? ` If you do not answer by ${clockOf(block.expiresAt)}, nothing is removed and EVA carries on.` : ''}
        </p>
        {error && <div className="u-inline-note u-bad" role="alert">{error}</div>}
      </div>
    </Dialog>
  )
}

const CHAT_OUTCOME: Record<string, string> = { trashed: 'to the trash', deleted: 'deleted permanently', kept: 'kept', skipped: 'left' }
const SETUP_OUTCOME: Record<string, string> = { deleted: 'deleted', restored: 'put back', kept: 'kept', skipped: 'left' }

/** The request in the turn, once answered (or read back from history). While it waits, the dialog is the card. */
export function RemovalRecord({ block }: { block: RemovalBlock }) {
  const r = block.results
  const head = block.status === 'waiting' ? 'Waiting for your answer'
    : r?.error ? 'The removal could not be done'
    : block.status === 'removed' ? (block.content || removalSummary(r) || 'Removed')
    : block.status === 'declined' ? 'You kept them'
    : block.status === 'timed_out' ? 'Nobody answered, so nothing was removed'
    : 'The run was stopped before you answered'
  const count = block.plan?.totals.chats
  return (
    <div className="u-qp-wrap">
      <section className="u-qp" aria-label="EVA asked to remove chats">
        <div className="u-qp-head"><span className="u-qp-q">{count ? `EVA asked to remove ${plural(count, 'finished chat')}` : 'EVA asked to remove finished chats'}</span></div>
        <div className="u-sg-body">
          <p className="u-qp-desc" style={{ margin: 0 }}>{head}</p>
          {r?.error && <p className="u-qp-desc u-bad" style={{ margin: 0 }}>{r.error}</p>}
          {!r?.error && (r?.chats ?? []).map(c => (
            <div key={c.id} className="u-qa-row"><span className="u-qp-label">{c.title || 'Untitled chat'}</span><span className="u-qp-desc">{CHAT_OUTCOME[c.outcome] ?? c.outcome}{c.why ? ` (${c.why})` : ''}</span></div>
          ))}
          {!r?.error && (r?.set_up ?? []).map(s => (
            <div key={s.id} className="u-qa-row"><span className="u-qp-label">{s.name}</span><span className="u-qp-desc">{SETUP_OUTCOME[s.outcome] ?? s.outcome}{s.why ? ` (${s.why})` : ''}</span></div>
          ))}
        </div>
      </section>
    </div>
  )
}
