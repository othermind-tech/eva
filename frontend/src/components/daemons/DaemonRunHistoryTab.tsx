import { useState } from 'react'
import { Loader2, AlertTriangle, History, StopCircle } from 'lucide-react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { daemonsApi } from '@/api/daemons'
import type { DaemonExecutionSummary, DaemonLifecycleStatus } from '@/types/api'
import { formatTokens } from '@/lib/utils'
import { formatDurationMs, formatRelativeTime, daemonRunStatusConfig } from './daemonFormat'
import { terminationLabel, terminationText } from './daemonRuns'
import { Badge } from '@/ui'

// ── Daemon run history tab ────────────────────────────────────────────────────
export default function DaemonRunHistoryTab({ daemonName, lifecycleStatus, queuedRuns }: { daemonName: string; lifecycleStatus: DaemonLifecycleStatus | undefined; queuedRuns: number }) {
  const qc = useQueryClient()
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [dropped,  setDropped]  = useState(0)     // waiting runs that the last Cancel dropped

  const toggleExpand = (id: string) => {
    setExpanded(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id); else next.add(id)
      return next
    })
  }

  const { data: runs = [], isLoading, isError } = useQuery<DaemonExecutionSummary[]>({
    queryKey:        ['daemon-executions', daemonName],
    queryFn:         () => daemonsApi.getExecutions(daemonName, 20),
    // no timer: the daemon events (started, updated, completed, failed, cancelled) refresh this list (useEventStream)
  })

  const { mutate: cancelRun, isPending: cancelling } = useMutation({
    mutationFn: () => daemonsApi.cancel(daemonName),
    onSuccess:  r => {
      setDropped(r.queued_dropped ?? 0)
      void qc.invalidateQueries({ queryKey: ['daemon-executions', daemonName] })
      void qc.invalidateQueries({ queryKey: ['daemons'] })
      void qc.invalidateQueries({ queryKey: ['daemon', daemonName] })
    },
  })

  if (isLoading) return (
    <div className="flex items-center gap-2 py-8 text-xs" style={{ color: 'var(--text-3)' }}>
      <Loader2 size={12} className="u-spin" /> Loading history…
    </div>
  )

  if (isError) return (
    <div className="flex items-center gap-2 py-6 text-xs" style={{ color: 'var(--bad)' }}>
      <AlertTriangle size={12} /> Failed to load execution history
    </div>
  )

  if (runs.length === 0) return (
    <div className="flex flex-col items-center gap-2 py-10">
      <History size={22} style={{ color: 'var(--text-3)' }} />
      <p className="text-xs" style={{ color: 'var(--text-3)' }}>No executions recorded yet</p>
    </div>
  )

  return (
    <div className="flex flex-col gap-2">
      {dropped > 0 && (
        <div className="u-inline-note" role="status">
          Cancelled. {dropped} waiting run{dropped === 1 ? ' was' : 's were'} dropped too.
        </div>
      )}
      {lifecycleStatus === 'running' && (
        <div className="flex items-center justify-between px-3 py-2 rounded-lg text-xs"
          style={{ background: 'color-mix(in srgb, var(--accent) 7%, transparent)', border: '1px solid color-mix(in srgb, var(--accent) 20%, transparent)' }}
        >
          <div className="flex items-center gap-1.5" style={{ color: 'var(--accent)' }}>
            <Loader2 size={10} className="u-spin" /> Daemon is running
            {queuedRuns > 0 && ` · ${queuedRuns} waiting (Cancel drops ${queuedRuns === 1 ? 'it' : 'them'} too)`}
          </div>
          <button onClick={() => cancelRun()} disabled={cancelling}
            className="flex items-center gap-1 px-2 py-0.5 rounded text-xs font-semibold"
            style={{ background: 'var(--bad)', color: '#fff' }}
          >
            {cancelling ? <Loader2 size={9} className="u-spin" /> : <StopCircle size={9} />} Cancel
          </button>
        </div>
      )}

      {runs.map(run => {
        const sc          = daemonRunStatusConfig(run.status)
        const isFailed    = run.status === 'failed'
        const hasError    = isFailed && !!run.error_message
        const isExpanded  = expanded.has(run.execution_id)
        const errPreview  = run.error_message ?? ''
        const errTrimmed  = errPreview.length > 200 ? errPreview.slice(0, 200) + '…' : errPreview
        const hasMore     = errPreview.length > 200

        // Token + model meta line — only render when data is present
        // Section 103 - reasoning is a subset of completion, so adding it on top double-counts
        const totalTok = (run.prompt_tokens ?? 0) + (run.completion_tokens ?? 0)
        const showMeta = !!(run.model_used || run.provider_used || totalTok > 0)

        return (
          <div
            key={run.execution_id}
            className="rounded-lg overflow-hidden"
            style={{
              background: 'var(--surface-1)',
              border: `1px solid ${isFailed ? 'color-mix(in srgb, var(--bad) 25%, transparent)' : 'var(--border)'}`,
            }}
          >
            {/* ── Row ── */}
            <div className="px-3 py-2.5 flex flex-col gap-1.5">
              {/* Row 1: status badge + duration */}
              <div className="flex items-center justify-between">
                <span style={{ fontSize: 'var(--fs-xs)', fontWeight: 600, padding: '2px 6px', borderRadius: '999px', background: sc.bg, color: sc.color, border: `1px solid ${sc.border}`, whiteSpace: 'nowrap' }}>
                  {sc.label}
                </span>
                <span className="font-mono" style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>
                  {formatDurationMs(run.duration_ms)}
                </span>
              </div>

              {/* Row 2: execution ID + relative time */}
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono truncate" style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>{run.execution_id}</span>
                <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', flexShrink: 0 }}>{formatRelativeTime(run.created_at)}</span>
              </div>

              {/* Row 3: model / provider / tokens — only when data available */}
              {showMeta && (
                <div className="flex items-center gap-2 flex-wrap" style={{ marginTop: 1 }}>
                  {(run.provider_used || run.model_used) && (
                    <span className="font-mono" style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 4, padding: '1px 5px' }}>
                      {[run.provider_used, run.model_used].filter(Boolean).join(' / ')}
                    </span>
                  )}
                  {totalTok > 0 && (
                    <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>
                      {formatTokens(totalTok)} tok
                    </span>
                  )}
                </div>
              )}

              {/* Row 4a: a cancelled run is not an error: why it ended, in the sentence the backend wrote (Q-15) */}
              {run.status === 'cancelled' && (
                <div className="flex items-center gap-1.5 flex-wrap mt-0.5">
                  {terminationLabel(run.termination_reason) && <Badge tone="warn">{terminationLabel(run.termination_reason)}</Badge>}
                  <p className="u-monitor-line">{terminationText(run)}</p>
                </div>
              )}

              {/* Row 4: error chip — failed runs only */}
              {isFailed && run.termination_reason && (
                <div className="flex items-center gap-1.5 mt-0.5">
                  <span style={{
                    fontSize: 'var(--fs-xs)', fontWeight: 600, padding: '1px 6px', borderRadius: '999px',
                    background: 'color-mix(in srgb, var(--bad) 12%, transparent)', color: 'var(--bad)',
                    border: '1px solid color-mix(in srgb, var(--bad) 30%, transparent)', whiteSpace: 'nowrap',
                  }}>
                    {run.termination_reason}
                  </span>
                  {hasError && (
                    <button
                      onClick={() => toggleExpand(run.execution_id)}
                      className="font-mono"
                      style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', background: 'none', border: 'none', padding: 0, cursor: 'pointer', textDecoration: 'underline' }}
                    >
                      {isExpanded ? 'hide' : 'details'}
                    </button>
                  )}
                </div>
              )}
            </div>

            {/* ── Expandable error block ── */}
            {hasError && isExpanded && (
              <div
                style={{
                  borderTop: '1px solid color-mix(in srgb, var(--bad) 15%, transparent)',
                  background: 'color-mix(in srgb, var(--bad) 4%, transparent)',
                  padding: '8px 12px',
                }}
              >
                <pre style={{
                  fontFamily: 'var(--font-mono)',
                  fontSize: 'var(--fs-xs)',
                  color: 'var(--bad)',
                  whiteSpace: 'pre-wrap',
                  wordBreak: 'break-all',
                  margin: 0,
                  lineHeight: 1.55,
                }}>
                  {isExpanded && !hasMore ? errPreview : errTrimmed}
                </pre>
                {hasMore && (
                  <button
                    onClick={e => { e.stopPropagation(); /* already fully shown when expanded */ }}
                    style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', marginTop: 4, background: 'none', border: 'none', padding: 0, cursor: 'default' }}
                  >
                    {errPreview.length} chars total
                  </button>
                )}
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}
