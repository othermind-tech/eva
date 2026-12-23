import { useMemo, useState } from 'react'
import { ScrollText } from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import { projectsApi } from '@/api/projects'
import { parseJournal } from '@/lib/journal'
import type { JournalEntry, JournalFileChange } from '@/lib/journal'

// The project's Journal tab (S-17): one card per run, newest first. After a run in a project the backend's artifact
// updater edits tasks / knowledge / errors; the journal line says exactly which lines it added and removed, so the
// user can see (and judge) what the project memory wrote. A change to the project's rules that waits for approval is
// pointed out, because the decision is made in the proposals banner at the top of the project. See lib/journal.ts.

const SHOWN = 20

const when = (iso: string | null): string => {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

function FileChange({ c }: { c: JournalFileChange }) {
  return (
    <div style={{ marginTop: 6 }}>
      <div className="flex items-center gap-2" style={{ fontSize: 'var(--fs-xs)' }}>
        <code style={{ color: 'var(--text-2)', fontFamily: 'var(--font-mono)' }}>{c.file}</code>
        <span style={{ color: 'var(--ok)', fontFamily: 'var(--font-mono)' }}>+{c.added}</span>
        <span style={{ color: 'var(--bad)', fontFamily: 'var(--font-mono)' }}>−{c.removed}</span>
      </div>
      <div style={{ marginTop: 3, borderLeft: '1px solid var(--border)', paddingLeft: 8, display: 'flex', flexDirection: 'column', gap: 2 }}>
        {c.lines.map((l, i) => (
          <div key={i} className="flex gap-2" style={{ fontSize: 'var(--fs-xs)', lineHeight: 1.5 }}>
            <span style={{ flexShrink: 0, width: 10, fontFamily: 'var(--font-mono)', color: l.sign === '+' ? 'var(--ok)' : 'var(--bad)' }}>
              {l.sign === '+' ? '+' : '−'}
            </span>
            <span style={{
              fontFamily: 'var(--font-mono)', wordBreak: 'break-word', minWidth: 0,
              color: l.sign === '+' ? 'var(--text-2)' : 'var(--text-3)',
              textDecoration: l.sign === '-' ? 'line-through' : 'none',
            }}>
              {l.text}
            </span>
          </div>
        ))}
        {c.more > 0 && (
          <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>…and {c.more} more {c.more === 1 ? 'line' : 'lines'} not listed</span>
        )}
      </div>
    </div>
  )
}

// `stillWaiting`: how many proposals are pending NOW (only passed to the newest entry that proposed something). An
// old entry says what the run did; it must not claim something is waiting that was decided since.
function Entry({ e, stillWaiting }: { e: JournalEntry; stillWaiting: number }) {
  const quiet = e.changes.length === 0 && e.proposed === 0
  return (
    <div style={{ padding: quiet ? '6px 12px' : '10px 12px', borderRadius: 'var(--r-ctl)', background: 'var(--surface-1)', border: '1px solid var(--border)' }}>
      <div className="flex items-baseline gap-2" style={{ flexWrap: 'wrap' }}>
        {e.stamp && <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', fontFamily: 'var(--font-mono)' }}>{when(e.stamp)}</span>}
        {e.turn !== null && <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>turn {e.turn}</span>}
        {e.agent && e.agent !== 'eva' && <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>{e.agent}</span>}
        <span style={{ fontSize: 'var(--fs-xs)', color: quiet ? 'var(--text-3)' : 'var(--text-2)', lineHeight: 1.5, wordBreak: 'break-word', minWidth: 0 }}>{e.text}</span>
      </div>

      {e.changes.map(c => <FileChange key={c.file} c={c} />)}
      {e.truncated && (
        <p style={{ margin: '6px 0 0', fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>The list of changes was cut at the journal's length limit.</p>
      )}

      {e.proposed > 0 && (
        <div className="flex items-start gap-2" style={{ marginTop: 8, padding: '6px 8px', borderRadius: 6, background: 'color-mix(in srgb, var(--warn) 7%, transparent)', border: '1px solid color-mix(in srgb, var(--warn) 25%, transparent)' }}>
          <ScrollText size={12} style={{ color: 'var(--warn)', flexShrink: 0, marginTop: 2 }} />
          <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--warn)', lineHeight: 1.5 }}>
            {e.proposed === 1 ? 'This run proposed 1 change to this project’s rules.' : `This run proposed ${e.proposed} changes to this project’s rules.`}
            {stillWaiting > 0 && ` ${stillWaiting} ${stillWaiting === 1 ? 'is' : 'are'} still waiting for your approval: decide in the banner at the top of this project.`}
          </span>
        </div>
      )}
    </div>
  )
}

export default function JournalView({ text, projectId }: { text: string; projectId: string }) {
  const entries = useMemo(() => parseJournal(text).reverse(), [text])   // newest first
  const [showAll, setShowAll] = useState(false)
  const [raw, setRaw] = useState(false)
  // The same query the proposals banner uses (one request, shared)
  const { data: proposals = [] } = useQuery({
    queryKey: ['policy-proposals', projectId],
    queryFn:  () => projectsApi.listPolicyProposals(projectId, 'all'),
    refetchInterval: 60_000,
    staleTime: 15_000,
  })
  const pendingNow = proposals.filter(p => p.status === 'pending').length
  const newestProposing = entries.find(e => e.proposed > 0)?.id

  if (raw) {
    return (
      <div>
        <button className="text-xs" style={{ color: 'var(--text-3)', marginBottom: 8 }} onClick={() => setRaw(false)}>← Back to the readable view</button>
        <pre className="text-xs leading-relaxed whitespace-pre-wrap rounded-xl p-4" style={{ background: 'var(--surface-1)', border: '1px solid var(--border)', color: 'var(--text-2)', fontFamily: 'var(--font-mono)', fontSize: 'var(--fs-xs)' }}>
          {text}
        </pre>
      </div>
    )
  }

  if (entries.length === 0) {
    return <p className="text-xs py-2" style={{ color: 'var(--text-3)' }}>Nothing has been written to the journal yet.</p>
  }

  const visible = showAll ? entries : entries.slice(0, SHOWN)
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div className="flex items-center" style={{ marginBottom: 2 }}>
        <p style={{ flex: 1, margin: 0, fontSize: 'var(--fs-xs)', color: 'var(--text-3)', lineHeight: 1.5 }}>
          What the project memory wrote after each run. It does not ask before writing; this is where you can see it.
        </p>
        <button className="text-xs" style={{ color: 'var(--text-3)', flexShrink: 0 }} onClick={() => setRaw(true)}>Raw text</button>
      </div>
      {visible.map(e => <Entry key={e.id} e={e} stillWaiting={e.id === newestProposing ? pendingNow : 0} />)}
      {entries.length > SHOWN && (
        <button className="text-xs" style={{ color: 'var(--text-3)', alignSelf: 'flex-start', marginTop: 4 }} onClick={() => setShowAll(v => !v)}>
          {showAll ? `Show only the latest ${SHOWN}` : `Show all ${entries.length} entries`}
        </button>
      )}
    </div>
  )
}
