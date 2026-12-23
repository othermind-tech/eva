import { useEffect, useState, type ReactNode } from 'react'
import { ChevronDown, ChevronRight, Loader2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import { fmtElapsed, groupStart, liveLabel, summarizeGroup, type Member } from '@/lib/activity'
import { useChatStore, type ContentBlock } from '@/store/chatStore'

/**
 * A run of consecutive work (tool calls, reasoning, delegations) as one muted line, closed until clicked. Finished, it says what was done
 * ("Ran 3 commands, read 2 files"); while the run is still working in it, it is the live line: a spinner, what is being done now, and the
 * time. Opening it shows the individual rows, drawn as before.
 */
export default function ActivityGroup({ members, live, render }: {
  members: { block: Member; idx: number }[]
  /** the run is working in this group now (it is the last thing in the turn and the turn is still streaming) */
  live: boolean
  render: (block: ContentBlock, idx: number) => ReactNode
}) {
  const [open, setOpen] = useState(false)
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!live) return
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [live])

  // the run has stopped to ask whether to go on (step limit): it is waiting for the user, not for the last call, so no spinner and no clock
  const asking = useChatStore(s => s.stepLimitGate.status === 'active')
  const waiting = live && asking
  const { text, failed } = summarizeGroup(members)
  const started = groupStart(members)
  return (
    <div className="u-disc">
      <button type="button" className={cn('u-disc-h u-act-h', live && 'u-live')} onClick={() => setOpen(o => !o)} aria-expanded={open}>
        {live && !waiting && <Loader2 size={13} className="u-spin" aria-hidden style={{ flex: 'none' }} />}
        <span className="u-trunc">{waiting ? 'Waiting for your answer' : live ? liveLabel(members) : text}</span>
        {live && !waiting && started != null && <span className="u-act-t">{fmtElapsed(now - started)}</span>}
        {failed > 0 && <span className="u-act-bad">· {failed} failed</span>}
        {open ? <ChevronDown size={14} aria-hidden style={{ flex: 'none' }} /> : <ChevronRight size={14} aria-hidden style={{ flex: 'none' }} />}
      </button>
      {open && <div className="u-act-b">{members.map(m => <div key={m.idx}>{render(m.block, m.idx)}</div>)}</div>}
    </div>
  )
}
