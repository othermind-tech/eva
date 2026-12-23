import { ChevronRight } from 'lucide-react'
import { delegatingCallId } from '@/lib/delegation'
import { usePanelRequest } from '@/store/panelStore'
import { statusWord, summaryLine, useStoredDelegations } from '@/components/run/useRunDelegations'

// After a reload the stream's delegation blocks are gone: this draws the same one-line entry for each delegation of the tool call it belongs to,
// from the conversation's record. The line opens the delegation's thread in the Run tab.
export default function DelegationLines({ callId }: { callId: string }) {
  const { stored } = useStoredDelegations()
  const show = usePanelRequest(s => s.showDelegation)
  const mine = stored.filter(r => delegatingCallId(r.parentCallId) === callId)
  if (mine.length === 0) return null
  return (
    <>
      {mine.map(r => (
        <button key={`${r.key}|${r.laneId}`} type="button" className={`u-deleg-line${r.status === 'failed' ? ' u-deleg-bad' : ''}`} onClick={() => show(r.key)} aria-label={`Delegated to ${r.agentName}. Open its thread`}>
          <span>Delegated to <span className="u-mono">{r.agentName}</span>{summaryLine(r) ? ` · ${summaryLine(r)}` : ''} · {statusWord(r.status)}</span>
          <ChevronRight size={13} aria-hidden />
        </button>
      ))}
    </>
  )
}
