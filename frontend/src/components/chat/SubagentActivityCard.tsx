import { ChevronRight, Loader2 } from 'lucide-react'
import { formatDuration } from '@/lib/duration'
import { usePanelRequest } from '@/store/panelStore'
import { useRunDelegations } from '@/components/run/useRunDelegations'
import type { SubagentActivityBlock } from '@/store/chatStore'

// One line per delegation in the message ("Delegated to scribe · deepseek-flash · done · 1.8s ›"). What the subagent did (its text, its tool calls, its own
// checklist) is in the Run tab of the right-hand panel: this line opens that thread. Nothing streams into the message any more.
export default function SubagentActivityCard({ block }: { block: SubagentActivityBlock }) {
  const show = usePanelRequest(s => s.showDelegation)
  // the line follows the merged row: a background delegation outlives the stream, so the live block alone would say "running" for ever
  const row = useRunDelegations().all.find(r => r.key === block.key)
  const { agentName, startedAt, endedAt } = block
  const status = row && row.status !== 'unknown' ? row.status : block.status
  const durationMs = row?.durationMs ?? block.durationMs
  const model = row?.model ?? block.model
  const isRunning = status === 'running'
  const isFailed = status === 'failed'
  const isStopped = status === 'cancelled' || status === 'interrupted'
  const duration = isRunning ? null : durationMs != null ? formatDuration(durationMs) : endedAt ? formatDuration(endedAt - startedAt) : null

  return (
    <button type="button" className={`u-deleg-line${isFailed ? ' u-deleg-bad' : ''}`} onClick={() => show(block.key)} aria-label={`Delegated to ${agentName}. Open its thread`}>
      {isRunning && <Loader2 size={12} className="u-spin" aria-hidden />}
      <span>Delegated to <span className="u-mono">{agentName}</span>
        {model ? ` · ${model}` : ''}{' · '}{isRunning ? 'running…' : isStopped ? 'stopped' : isFailed ? `failed${duration ? ` · ${duration}` : ''}` : `done${duration ? ` · ${duration}` : ''}`}
      </span>
      <ChevronRight size={13} aria-hidden />
    </button>
  )
}
