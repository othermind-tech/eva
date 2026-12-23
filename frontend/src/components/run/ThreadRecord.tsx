import type { DelegationStepApi, DelegationThreadApi } from '@/types/api'

// The kept record of one delegation, step by step (the same shape for a chat's delegation and a daemon run's): its text, its tool calls and
// results, errors and its answer. Every text is clipped by the server, a result that touched a protected file is left out.

const short = (v: unknown, max = 160): string => {
  if (v == null) return ''
  const s = typeof v === 'string' ? v : JSON.stringify(v)
  return s.length > max ? s.slice(0, max - 1) + '…' : s
}

function Step({ s }: { s: DelegationStepApi }) {
  if (s.type === 'model') {
    return (
      <div className="u-th-step">
        {s.text && <p className="u-th-text">{s.text}</p>}
        {(s.tool_calls ?? []).map((c, i) => <div key={i} className="u-th-call"><span className="u-mono">{c.tool}</span> <span className="u-d">{short(c.arguments, 120)}</span></div>)}
      </div>
    )
  }
  if (s.type === 'tool') {
    return (
      <details className="u-th-step u-th-tool">
        <summary><span className="u-mono">{s.tool}</span> <span className={s.ok === false ? 'u-task-bad' : 'u-d'}>{s.ok === false ? 'failed' : s.ok ? 'ok' : ''}</span></summary>
        {s.arguments != null && <pre className="u-th-pre">{short(s.arguments, 400)}</pre>}
        {s.result != null && <pre className="u-th-pre">{short(s.result, 800)}</pre>}
      </details>
    )
  }
  if (s.type === 'error') return <div className="u-inline-note u-bad" role="note">{s.text}</div>
  if (s.type === 'approval') return <div className="u-th-step u-d">An approval was asked for this step.</div>
  return null     // `tasks` steps are the checklist, shown apart
}

export default function ThreadRecord({ data, fallback }: { data: DelegationThreadApi; fallback?: string | null }) {
  const answer = data.delegation.final_text
  return (
    <>
      {!answer && data.steps.filter(s => s.type !== 'tasks').length === 0 && <p className="u-help">{fallback || 'Nothing was recorded for this delegation.'}</p>}
      {data.steps.map((s, i) => <Step key={i} s={s} />)}
      {data.truncated && <p className="u-help">Only the first steps are shown.</p>}
      {answer && !data.steps.some(s => (s.type === 'model' || s.type === 'error') && s.text?.trim() === answer.trim()) && <div className="u-th-final"><div className="u-d">{data.delegation.status === 'failed' ? 'It failed' : 'Its answer'}</div><p className="u-th-text">{answer}</p></div>}
    </>
  )
}
