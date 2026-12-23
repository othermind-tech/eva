import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, Check, ChevronDown, ChevronRight, CircleDashed, FileText, Loader2, Play, ShieldQuestion, Sparkles, Wrench, X } from 'lucide-react'
import { daemonsApi } from '@/api/daemons'
import { serverTime } from '@/lib/serverTime'
import { formatTokens } from '@/lib/utils'
import { Badge, EmptyState, Segmented } from '@/ui'
import type { APIError, DaemonRunDetail as RunDetail, DaemonRunOutcome, DaemonRunStep } from '@/types/api'
import { formatDurationMs, formatRelativeTime } from './daemonFormat'
import { DaemonSubagentList, DaemonSubagentThread } from './DaemonSubagents'
import { approvalLine, argsPreview, asText, terminationLabel, terminationText } from './daemonRuns'

// One run of a daemon, step by step (GET /daemons/{name}/runs/last). The backend keeps the last 50 runs of a daemon and answers ONE per
// call: the latest, or the latest that ended as completed / failed / cancelled ("why did it fail at 09:00?"). The picker asks for each.
// A script daemon has no model steps: its result is a `note` step with the exit code and what the script printed.

const TONE = { completed: 'ok', failed: 'bad', cancelled: 'warn', running: 'accent' } as const
const LABEL = { completed: 'Completed', failed: 'Failed', cancelled: 'Cancelled', running: 'Running' } as const
const OUTCOMES: { value: DaemonRunOutcome; label: string }[] = [
  { value: 'any', label: 'Latest' }, { value: 'completed', label: 'Last completed' }, { value: 'failed', label: 'Last failed' }, { value: 'cancelled', label: 'Last cancelled' },
]

const clock = (at: string | null | undefined) => (at ? serverTime(at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '')

/** A step the user can open: a line, and the details under it. Same look as the tool calls of a chat. */
function Disc({ head, children }: { head: React.ReactNode; children: React.ReactNode }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="u-disc">
      <button type="button" className="u-disc-h" aria-expanded={open} onClick={() => setOpen(o => !o)}>
        {open ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}
        {head}
      </button>
      {open && <div className="u-disc-b">{children}</div>}
    </div>
  )
}

function Step({ s }: { s: DaemonRunStep }) {
  const time = <span className="u-run-time">{clock(s.at)}</span>
  switch (s.type) {
    case 'trigger':
      return <li className="u-run-step">{time}<Play size={13} aria-hidden /><div className="u-grow"><span className="u-help">Started by</span><p className="u-run-text">{s.text}</p></div></li>

    case 'model':
      return (
        <li className="u-run-step">{time}<Sparkles size={13} aria-hidden />
          <div className="u-grow">
            {s.text && <p className="u-run-text">{s.text}</p>}
            {s.tool_calls?.map((c, i) => <p key={i} className="u-run-call">→ {c.tool}({argsPreview(c.arguments, 70)})</p>)}
            {(s.model || s.tokens) && (
              <p className="u-help">{[s.model, s.tokens && (s.tokens.prompt || s.tokens.completion) ? `${formatTokens((s.tokens.prompt ?? 0) + (s.tokens.completion ?? 0))} tokens` : null].filter(Boolean).join(' · ')}</p>
            )}
          </div>
        </li>
      )

    case 'tool': {
      const Icon = s.ok === true ? Check : s.ok === false ? X : CircleDashed
      const tone = s.ok === true ? 'u-ok' : s.ok === false ? 'u-bad' : ''
      const result = asText(s.result)
      return (
        <li className="u-run-step">{time}<Wrench size={13} aria-hidden />
          <div className="u-grow">
            <Disc head={<><Icon size={13} className={tone} aria-hidden /><b className="u-mono">{s.tool}</b><span className="u-faint u-trunc">{argsPreview(s.arguments)}</span></>}>
              {s.arguments !== undefined && <pre className="u-codebox u-argblock">{asText(s.arguments)}</pre>}
              {result && <pre className={`u-codebox u-argblock ${s.ok === false ? 'u-bad' : ''}`}>{result}</pre>}
            </Disc>
          </div>
        </li>
      )
    }

    case 'note':
      return <li className="u-run-step">{time}<FileText size={13} aria-hidden /><div className="u-grow"><pre className="u-codebox u-argblock">{s.text}</pre></div></li>

    case 'error':
      return <li className="u-run-step">{time}<AlertTriangle size={13} className="u-bad" aria-hidden /><div className="u-grow"><p className="u-run-text u-bad">{s.text}</p></div></li>

    case 'approval':
      return (
        <li className="u-run-step">{time}<ShieldQuestion size={13} className="u-warn" aria-hidden />
          <div className="u-grow"><p className="u-run-text">{approvalLine(s)}</p>{s.note && <p className="u-help">{s.note}</p>}</div>
        </li>
      )

    default:   // a type this version does not know: its text is still shown
      return s.text ? <li className="u-run-step">{time}<CircleDashed size={13} aria-hidden /><div className="u-grow"><p className="u-run-text">{s.text}</p></div></li> : null
  }
}

function Summary({ run }: { run: RunDetail }) {
  const tokens = (run.prompt_tokens ?? 0) + (run.completion_tokens ?? 0)
  const reason = run.status === 'cancelled' ? terminationLabel(run.termination_reason) : run.status === 'failed' ? run.termination_reason : null
  return (
    <div className="u-note-box u-drun-head">
      <div className="u-row">
        <Badge tone={TONE[run.status]}>{LABEL[run.status] ?? run.status}</Badge>
        {run.execution_mode === 'script' && <Badge scope>Script</Badge>}
        {reason && <Badge scope>{reason}</Badge>}
        <span className="u-grow" />
        <span className="u-help">{formatRelativeTime(run.created_at)}{run.duration_ms ? ` · ${formatDurationMs(run.duration_ms)}` : ''}</span>
      </div>
      {run.status === 'cancelled' && <p className="u-monitor-line">{terminationText(run)}</p>}
      {run.status === 'failed' && run.error_message && <p className="u-monitor-line u-bad">{run.error_message}</p>}
      {run.status === 'running' && <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> In progress: the steps so far.</p>}
      <p className="u-help u-mono u-trunc">{run.execution_id}</p>
      {(run.model_used || run.provider_used || tokens > 0) && (
        <p className="u-help">{[[run.provider_used, run.model_used].filter(Boolean).join(' / ') || null, tokens > 0 ? `${formatTokens(tokens)} tokens` : null].filter(Boolean).join(' · ')}</p>
      )}
    </div>
  )
}

export default function DaemonRunDetail({ name }: { name: string }) {
  const [outcome, setOutcome] = useState<DaemonRunOutcome>('any')
  // the subagent whose thread is open, and the run it belongs to (a newer run arriving goes back to the run view)
  const [lane, setLane] = useState<{ runId: string; laneId: string } | null>(null)

  // 404 means "no such run" (none yet, or none of that outcome among the last 50), not an error
  const { data: run, isLoading, isError, error } = useQuery<RunDetail | null>({
    queryKey: ['daemon-run-last', name, outcome],
    queryFn: async () => {
      try { return await daemonsApi.lastRun(name, outcome) } catch (e) { if ((e as APIError)?.status === 404) return null; throw e }
    },
    refetchInterval: q => (q.state.data?.status === 'running' ? 4_000 : false),
    retry: false,
  })

  if (isLoading) return <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> Loading the run…</p>
  if (isError) return <p className="u-help u-bad">{(error as unknown as APIError)?.status === 422 ? 'The backend did not accept that choice.' : 'Could not load the run.'}</p>

  // Nothing at all: the picker would only offer empty choices
  if (!run && outcome === 'any') {
    return <EmptyState icon={<Play />} title="No runs recorded yet">Trigger this daemon with the button below, or wait for its next scheduled run.</EmptyState>
  }

  if (run && lane && lane.runId === run.execution_id) {
    return <DaemonSubagentThread daemon={name} runId={lane.runId} laneId={lane.laneId} onBack={() => setLane(null)} />
  }

  return (
    <div className="u-drun">
      <Segmented<DaemonRunOutcome> fill label="Which run" value={outcome} onChange={v => { setLane(null); setOutcome(v) }} options={OUTCOMES} />

      {!run && <p className="u-help">No {outcome} run among the last 50 runs of this daemon.</p>}

      {run && (
        <>
          <Summary run={run} />
          {run.record_available && <DaemonSubagentList daemon={name} runId={run.execution_id} running={run.status === 'running'} onOpen={laneId => setLane({ runId: run.execution_id, laneId })} />}
          {!run.record_available && <p className="u-help">The detail of this run is no longer kept. What is shown above is all that is left.</p>}
          {run.record_available && run.steps.length === 0 && <p className="u-help">This run has no steps yet.</p>}
          {run.steps.length > 0 && <ol className="u-run-steps">{run.steps.map(s => <Step key={s.seq} s={s} />)}</ol>}
          {run.truncated && (
            <p className="u-help">Only the first {run.steps.length} of {run.records_total} steps are shown. Long texts are cut.</p>
          )}
        </>
      )}
    </div>
  )
}
