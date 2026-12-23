import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, Loader2 } from 'lucide-react'
import { delegationsApi } from '@/api/delegations'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'
import { formatDuration } from '@/lib/duration'
import { StatusMark } from '@/components/run/SubagentsCard'
import TaskChecklist from '@/components/run/TaskChecklist'
import ThreadRecord from '@/components/run/ThreadRecord'
import { statusTone, statusWord } from '@/components/run/useRunDelegations'
import type { DelegationRowApi } from '@/types/api'
import { Badge, Button, IconButton } from '@/ui'

// The subagents of ONE daemon run (GET /daemons/{name}/runs/{run_id}/delegations): the same rows and thread as a chat's Run tab, read from
// the run's record. There is no Stop here (the backend has no call for a daemon run's delegation). A run with no delegation shows nothing.

const meta = (r: DelegationRowApi) => [r.model, r.duration_ms != null && r.status !== 'running' ? formatDuration(r.duration_ms) : null].filter(Boolean).join(' · ')
const initial = (name: string) => (name[0] ?? '?').toUpperCase()

export function DaemonSubagentList({ daemon, runId, running, onOpen }: { daemon: string; runId: string; running: boolean; onOpen: (laneId: string) => void }) {
  const { data, isError, error, refetch } = useQuery({
    queryKey: ['daemon-delegations', daemon, runId],
    queryFn: () => delegationsApi.daemonList(daemon, runId),
    refetchInterval: running ? 4_000 : false,
    staleTime: 0,
    retry: false,
  })
  if (isError) {
    return (
      <div className="u-inline-note u-bad" role="alert">
        {isUnreachableError(error) ? "Couldn't reach the server." : extractErrorDetail(error, 'Could not load the subagents of this run.')} <Button size="sm" onClick={() => { void refetch() }}>Try again</Button>
      </div>
    )
  }
  const rows = data?.delegations ?? []
  if (rows.length === 0) return null
  const total = data?.total ?? rows.length

  return (
    <section className="u-run-card" aria-label="Subagents">
      <div className="u-run-head">
        <h3>Subagents</h3>
        <span className="u-grow" />
        <span className="u-d">{total} in this run</span>
      </div>
      <ul className="u-ag-list">
        {rows.map(r => (
          <li key={r.lane_id} className="u-ag-item" style={{ paddingLeft: (Math.max(r.depth ?? 1, 1) - 1) * 16 }}>
            <button type="button" className="u-ag-row" onClick={() => onOpen(r.lane_id)} aria-label={`${r.agent_name}, ${statusWord(r.status)}. Open its thread`}>
              <span className="u-ag-ic" aria-hidden>{initial(r.agent_name)}</span>
              <span className="u-grow u-ag-main">
                <span className="u-t u-block u-lib-name">{r.agent_name}{r.background ? <span className="u-d"> · background</span> : null}</span>
                <span className="u-d u-block u-lib-name">{meta(r) || r.description || ' '}</span>
              </span>
              <StatusMark status={r.status} />
              <Badge tone={statusTone(r.status)}>{statusWord(r.status)}</Badge>
            </button>
          </li>
        ))}
      </ul>
      {total > rows.length && <p className="u-help">Only {rows.length} of {total} are shown.</p>}
    </section>
  )
}

export function DaemonSubagentThread({ daemon, runId, laneId, onBack }: { daemon: string; runId: string; laneId: string; onBack: () => void }) {
  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['daemon-delegation-thread', daemon, runId, laneId],
    queryFn: () => delegationsApi.daemonThread(daemon, runId, laneId),
    refetchInterval: q => (q.state.data?.delegation.status === 'running' ? 4_000 : false),
    staleTime: 0,
  })
  const d = data?.delegation
  const tokens = d?.tokens

  return (
    <div className="u-drun">
      <div className="u-th-head">
        <IconButton label="Back to the run" onClick={onBack}><ArrowLeft size={16} /></IconButton>
        {d && (
          <>
            <span className="u-ag-ic" aria-hidden>{initial(d.agent_name)}</span>
            <div className="u-grow u-ag-main">
              <div className="u-t u-lib-name">{d.agent_name}</div>
              <div className="u-d u-lib-name">{[meta(d), tokens ? `${tokens.prompt + tokens.completion} tokens` : null].filter(Boolean).join(' · ')}</div>
            </div>
            <Badge tone={statusTone(d.status)}>{statusWord(d.status)}</Badge>
          </>
        )}
      </div>
      {isLoading && <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> Loading…</p>}
      {isError && (
        <div className="u-inline-note u-bad" role="alert">
          {isUnreachableError(error) ? "Couldn't reach the server." : extractErrorDetail(error, 'Could not load this thread.')} <Button size="sm" onClick={() => { void refetch() }}>Try again</Button>
        </div>
      )}
      {d?.description && <p className="u-help">{d.description}</p>}
      {d?.stop_reason && <div className="u-inline-note" role="note">Stopped with the reason: {d.stop_reason}</div>}
      {data?.tasks && data.tasks.length > 0 && (
        <section className="u-run-card" aria-label="Checklist of this subagent">
          <div className="u-run-head"><h3>Progress</h3></div>
          <TaskChecklist items={data.tasks} />
        </section>
      )}
      {data && (
        <section className="u-run-card" aria-label="Thread">
          <div className="u-run-head"><h3>Thread</h3></div>
          <ThreadRecord data={data} />
        </section>
      )}
    </div>
  )
}
