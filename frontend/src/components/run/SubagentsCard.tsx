import { useState } from 'react'
import { Check, ChevronDown, ChevronRight, CircleDashed, Loader2, X } from 'lucide-react'
import { formatDuration } from '@/lib/duration'
import { usePanelRequest } from '@/store/panelStore'
import { Badge, Button } from '@/ui'
import StopControl from './StopControl'
import { canStop, statusWord, statusTone, summaryLine, type DelegationRow, type DelegationStatus, type RunDelegations } from './useRunDelegations'
import { useStopDelegation } from './useStopDelegation'
import { useTick } from './useTick'

// The "Subagents" card of the Run tab, for the whole chat: Active (running now, each with its elapsed time, the tool it is in and a Stop button),
// This run (what the latest run finished) and Earlier (older runs, collapsed, with "Load more"). Rows are indented by `depth`; each opens its thread.
// Status is an icon AND a word; the agent's initial stands in for an icon (an agent made on the fly has no description or picture).

export function StatusMark({ status }: { status: DelegationStatus }) {
  if (status === 'running') return <Loader2 size={14} className="u-spin u-task-run" aria-hidden />
  if (status === 'completed') return <Check size={14} className="u-task-ok" aria-hidden />
  if (status === 'failed') return <X size={14} className="u-task-bad" aria-hidden />
  return <CircleDashed size={14} className="u-task-warn" aria-hidden />
}

function Row({ r, now, stop }: { r: DelegationRow; now: number; stop: ReturnType<typeof useStopDelegation> }) {
  const show = usePanelRequest(s => s.showDelegation)
  const running = r.status === 'running'
  const elapsed = running && r.startedAt ? formatDuration(Math.max(0, now - r.startedAt * 1000)) : null
  const stopping = stop.stopping(r)
  const sub = running
    ? [elapsed, r.currentTool ? `in ${r.currentTool}` : r.model].filter(Boolean).join(' · ')
    : [summaryLine(r), r.stopReason ? `reason: ${r.stopReason}` : null].filter(Boolean).join(' · ') || r.description || ' '
  return (
    <li style={{ paddingLeft: (Math.max(r.depth, 1) - 1) * 16 }} className="u-ag-item">
      <button type="button" className="u-ag-row" onClick={() => show(r.key)} aria-label={`${r.agentName}, ${statusWord(r.status)}. Open its thread`}>
        <span className="u-ag-ic" aria-hidden>{(r.agentName[0] ?? '?').toUpperCase()}</span>
        <span className="u-grow u-ag-main">
          <span className="u-t u-block u-lib-name">{r.agentName}{r.background ? <span className="u-d"> · background</span> : null}</span>
          <span className="u-d u-block u-lib-name">{sub}</span>
        </span>
        <StatusMark status={r.status} />
        <Badge tone={statusTone(r.status)}>{stopping ? 'stopping…' : statusWord(r.status)}</Badge>
      </button>
      {canStop(r) && <StopControl agentName={r.agentName} stopping={stopping} onStop={reason => stop.stop(r, reason)} />}
    </li>
  )
}

function Group({ title, children }: { title: string; children: React.ReactNode }) {
  return <div className="u-ag-group"><div className="u-ag-gh">{title}</div><ul className="u-ag-list">{children}</ul></div>
}

export default function SubagentsCard({ d }: { d: RunDelegations }) {
  const { active, thisRun, earlier, total, hasMore, fetchMore, fetchingMore } = d
  const [open, setOpen] = useState(false)
  const stop = useStopDelegation()
  const now = useTick(active.length > 0)
  const earlierCount = Math.max(earlier.length, (total ?? 0) - active.length - thisRun.length)

  return (
    <section className="u-run-card" aria-label="Subagents">
      <div className="u-run-head">
        <h3>Subagents</h3>
        <span className="u-grow" />
        <span className="u-d">{active.length > 0 ? `${active.length} running` : total != null ? `${total} in this chat` : ''}</span>
      </div>
      {stop.error && <div className="u-inline-note u-bad" role="alert">{stop.error}</div>}

      {active.length > 0 && <Group title={`Active · ${active.length}`}>{active.map(r => <Row key={`${r.key}|${r.laneId ?? ''}`} r={r} now={now} stop={stop} />)}</Group>}
      {thisRun.length > 0 && <Group title={`This run · ${thisRun.length}`}>{thisRun.map(r => <Row key={`${r.key}|${r.laneId ?? ''}`} r={r} now={now} stop={stop} />)}</Group>}

      {earlierCount > 0 && (
        <div className="u-ag-group">
          <button type="button" className="u-ag-gh u-ag-toggle" aria-expanded={open} onClick={() => setOpen(o => !o)}>
            {open ? <ChevronDown size={13} aria-hidden /> : <ChevronRight size={13} aria-hidden />} Earlier · {earlierCount}
          </button>
          {open && (
            <>
              <ul className="u-ag-list">{earlier.map(r => <Row key={`${r.key}|${r.laneId ?? ''}`} r={r} now={now} stop={stop} />)}</ul>
              {hasMore && <Button size="sm" onClick={fetchMore} loading={fetchingMore}>Load more</Button>}
            </>
          )}
        </div>
      )}
    </section>
  )
}
