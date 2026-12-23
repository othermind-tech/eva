import { useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { ChevronDown, ChevronRight, Layers } from 'lucide-react'
import type { SummaryBlock } from '@/store/chatStore'

// TR-08: the marker the backend leaves where "Summarize from here" starts. The messages after it are still shown in full; from this point
// the model reads this summary instead of them. Collapsed by default: a quiet line that says a summary is in effect, and where.
export default function SummaryRow({ block }: { block: SummaryBlock }) {
  const [open, setOpen] = useState(false)
  const covered = block.covered
  return (
    <div className="u-summary-row">
      <button type="button" className="u-disc-h" onClick={() => setOpen(v => !v)} aria-expanded={open} style={{ width: '100%' }}>
        <Layers size={14} aria-hidden style={{ color: 'var(--neural)' }} />
        <b>Summary from here</b>
        {typeof covered === 'number' && <span className="u-faint">covers {covered} {covered === 1 ? 'message' : 'messages'}</span>}
        <span className="u-grow" />
        {open ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}
      </button>
      <p className="u-faint" style={{ margin: '4px 0 0 22px', fontSize: 'var(--fs-xs)' }}>The messages below are still shown. From here on, EVA reads this summary instead of them.</p>
      {open && (
        // The summary is written in markdown (headings, lists)
        <div className="eva-prose" style={{ margin: '8px 0 2px 22px', fontSize: 'var(--fs-sm)', color: 'var(--text-2)', wordBreak: 'break-word' }}>
          {block.text ? <ReactMarkdown remarkPlugins={[remarkGfm]}>{block.text}</ReactMarkdown> : 'The summary text is empty.'}
        </div>
      )}
    </div>
  )
}
