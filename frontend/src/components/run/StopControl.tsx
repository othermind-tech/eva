import { useState } from 'react'
import { Loader2, MessageSquarePlus, Square } from 'lucide-react'
import { Button, IconButton, Input } from '@/ui'

// Stop one delegation. Stop acts at once; "add a reason" is a box beside it, never a dialog that has to be answered first (backend, 2026-12-02).
// The reason (500 characters at most) is told to the models of the run, can change what happens next ("use the staging folder instead"), and shows
// in the question the user gets if the run then wants to start a helper again.

export const REASON_MAX = 500

export default function StopControl({ agentName, stopping, onStop, labelled }: {
  agentName: string
  stopping: boolean
  onStop: (reason: string) => void
  /** The thread header has room for the word "Stop"; a row in the card has an icon. */
  labelled?: boolean
}) {
  const [withReason, setWithReason] = useState(false)
  const [reason, setReason] = useState('')
  const go = () => onStop(reason.trim())
  const icon = stopping ? <Loader2 size={13} className="u-spin" /> : <Square size={12} fill="currentColor" />

  return (
    <>
      {labelled
        ? <Button size="sm" disabled={stopping} onClick={go}>{icon} Stop</Button>
        : <IconButton label={stopping ? `Stopping ${agentName}` : `Stop ${agentName}`} disabled={stopping} onClick={go}>{icon}</IconButton>}
      {!stopping && (
        <IconButton label={`Add a reason for stopping ${agentName}`} pressed={withReason} onClick={() => setWithReason(v => !v)}><MessageSquarePlus size={14} /></IconButton>
      )}
      {withReason && !stopping && (
        <Input className="u-stop-reason" value={reason} maxLength={REASON_MAX} autoFocus onChange={e => setReason(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') go() }}
          placeholder="Reason (optional), then Stop" aria-label={`Reason for stopping ${agentName}`} />
      )}
    </>
  )
}
