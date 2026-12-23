import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, Loader2 } from 'lucide-react'
import { delegationsApi } from '@/api/delegations'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'
import { formatDuration } from '@/lib/duration'
import { useChatStore } from '@/store/chatStore'
import { usePanelRequest } from '@/store/panelStore'
import type { TaskItem } from '@/types/api'
import { Badge, Button, IconButton } from '@/ui'
import StopControl from './StopControl'
import TaskChecklist from './TaskChecklist'
import ThreadRecord from './ThreadRecord'
import { canStop, statusWord, statusTone, type DelegationRow } from './useRunDelegations'
import { useStopDelegation } from './useStopDelegation'

// One delegation's thread, in the Run tab: who it was, which model, how long, its own checklist, and what it did step by step.
// While it runs the thread is the stream's own events; once it is over (and after a reload) it is the record's thread
// (GET /conversations/{id}/delegations/{lane_id}). Every text is clipped by the server, a result that touched a protected file is left out.

export default function DelegationThread({ row }: { row: DelegationRow }) {
  const back = usePanelRequest(s => s.selectDelegation)
  const conversationId = useChatStore(s => s.activeConversationId)
  const liveTasks = useChatStore(s => s.messages.find(m => m.tasks && m.tasks[row.key])?.tasks?.[row.key])
  const useRecord = !!row.laneId && row.status !== 'running'
  const stop = useStopDelegation()
  const stopping = stop.stopping(row)

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['delegation-thread', conversationId, row.laneId],
    queryFn: () => delegationsApi.thread(conversationId!, row.laneId!),
    enabled: useRecord && !!conversationId,
    staleTime: 0,
  })

  const items: TaskItem[] | null = data?.tasks ?? liveTasks?.items ?? null
  const events = row.block?.events ?? []
  const tokens = row.tokens

  return (
    <div className="u-run">
      <div className="u-th-head">
        <IconButton label="Back to the run" onClick={() => back(null)}><ArrowLeft size={16} /></IconButton>
        <span className="u-ag-ic" aria-hidden>{(row.agentName[0] ?? '?').toUpperCase()}</span>
        <div className="u-grow u-ag-main">
          <div className="u-t u-lib-name">{row.agentName}</div>
          <div className="u-d u-lib-name">{[row.model, row.durationMs != null && row.status !== 'running' ? formatDuration(row.durationMs) : null, tokens ? `${tokens.prompt + tokens.completion} tokens` : null].filter(Boolean).join(' · ')}</div>
        </div>
        <Badge tone={statusTone(row.status)}>{stopping ? 'stopping…' : statusWord(row.status)}</Badge>
        {canStop(row) && <StopControl labelled agentName={row.agentName} stopping={stopping} onStop={reason => stop.stop(row, reason)} />}
      </div>
      {stop.error && <div className="u-inline-note u-bad" role="alert">{stop.error}</div>}
      {row.description && <p className="u-help">{row.description}</p>}
      {(data?.delegation.stop_reason ?? row.stopReason) && <div className="u-inline-note" role="note">Stopped with the reason: {data?.delegation.stop_reason ?? row.stopReason}</div>}

      {items && items.length > 0 && (
        <section className="u-run-card" aria-label="Checklist of this subagent">
          <div className="u-run-head"><h3>Progress</h3></div>
          <TaskChecklist items={items} />
        </section>
      )}

      <section className="u-run-card" aria-label="Thread">
        <div className="u-run-head"><h3>Thread</h3></div>
        {useRecord && isLoading && <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> Loading…</p>}
        {useRecord && isError && (
          <div className="u-inline-note u-bad" role="alert">
            {isUnreachableError(error) ? "Couldn't reach the server." : extractErrorDetail(error, 'Could not load this thread.')} <Button size="sm" onClick={() => { void refetch() }}>Try again</Button>
          </div>
        )}
        {useRecord && data && <ThreadRecord data={data} fallback={row.finalText} />}
        {!useRecord && (
          <>
            {events.length === 0 && <p className="u-help">{row.status === 'running' ? (row.block ? 'Starting…' : 'Still working. Its thread is shown when it finishes.') : row.finalText || 'No details were kept for this delegation.'}</p>}
            {events.filter(e => e.event === 'text' || e.event === 'tool_call').map((e, i) => (
              e.event === 'tool_call'
                ? <div key={i} className="u-th-call"><span className="u-mono">{e.toolName ?? 'tool'}</span></div>
                : <p key={i} className="u-th-text">{e.content}</p>
            ))}
            {row.status === 'running' && <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> Working…</p>}
          </>
        )}
      </section>
    </div>
  )
}
