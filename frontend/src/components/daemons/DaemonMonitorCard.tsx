import { useQuery } from '@tanstack/react-query'
import { Clock, ShieldQuestion } from 'lucide-react'
import { daemonsApi } from '@/api/daemons'
import { useReviewApproval, useWaitDetails, useWaitingDaemon } from '@/hooks/useDaemonApprovals'
import { Badge, Button } from '@/ui'
import DaemonRunDetail from './DaemonRunDetail'

// What the Monitor button of a daemon opens. A daemon has no chat, and the old replay stream it used (`/executions/{id}/stream`) does
// not exist on the backend, so this shows what the backend does give: whether a run waits for the user (with the way to answer it),
// and one run in detail (`GET /daemons/{name}/runs/last`): the latest, or the latest that failed, completed or was cancelled.
export default function DaemonMonitorCard({ name }: { name: string }) {
  const waiting = useWaitingDaemon(name)
  const wait = useWaitDetails(waiting)
  const { review, busy } = useReviewApproval()
  const { data: daemon } = useQuery({ queryKey: ['daemon', name], queryFn: () => daemonsApi.getOne(name) })

  return (
    <div className="u-monitor">
      <div className="u-row">
        <Clock size={16} aria-hidden />
        <b className="u-mono">{name}</b>
        <span className="u-grow" />
        {!!daemon?.queued_runs && <Badge>{daemon.queued_runs} waiting</Badge>}
        {waiting && <Badge tone="warn">Waiting for approval</Badge>}
      </div>

      {waiting && (
        <div className="u-inline-note u-warn u-risk" role="note">
          <ShieldQuestion size={14} aria-hidden />
          <span className="u-grow">
            This run is waiting for your answer{wait?.toolName ? ` to use ${wait.toolName}` : ''}. If nobody answers, the run is cancelled.
          </span>
          <Button size="sm" variant="primary" loading={busy === waiting.execution_id}
            onClick={() => { void review({ executionId: waiting.execution_id, conversationId: waiting.conversation_id, token: wait?.token }) }}>Review</Button>
        </div>
      )}

      {/* its own state (which run is picked) belongs to this daemon: another daemon starts again at the latest run */}
      <DaemonRunDetail key={name} name={name} />
    </div>
  )
}
