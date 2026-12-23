import { useState, type ReactNode } from 'react'
import { ChevronRight, ChevronDown } from 'lucide-react'
import { cn } from '@/lib/utils'

interface Props {
  summary: ReactNode
  children?: ReactNode
  defaultOpen?: boolean
  open?: boolean            // controlled mode: pass together with onOpenChange
  onOpenChange?: (open: boolean) => void
  tone?: 'default' | 'danger'
  disabled?: boolean        // no chevron or click when there is nothing to expand (for example while it is still running)
}

// Shared collapsed-line + expandable-body primitive for EVA's passive internal-process surfaces (tool calls, reasoning, subagent
// activity, coordinator phases, errors). It reads as one quiet line, not a card, so it does not compete with the streamed answer.
export default function InlineDisclosure({ summary, children, defaultOpen = false, open: controlledOpen, onOpenChange, tone = 'default', disabled = false }: Props) {
  const [uncontrolledOpen, setUncontrolledOpen] = useState(defaultOpen)
  const isControlled = controlledOpen !== undefined
  const open = isControlled ? controlledOpen : uncontrolledOpen
  const setOpen = (next: boolean) => {
    if (onOpenChange) onOpenChange(next)
    if (!isControlled) setUncontrolledOpen(next)
  }
  const canToggle = !disabled && children != null

  return (
    <div className="u-disc">
      <button type="button" className={cn('u-disc-h', tone === 'danger' && 'u-bad')} onClick={() => canToggle && setOpen(!open)} disabled={!canToggle} aria-expanded={canToggle ? open : undefined}>
        <span className="u-trunc">{summary}</span>
        {/* the chevron follows the label, so every label starts at the same left edge as the text around it */}
        {canToggle && (open ? <ChevronDown size={14} aria-hidden style={{ flex: 'none' }} /> : <ChevronRight size={14} aria-hidden style={{ flex: 'none' }} />)}
      </button>
      {open && canToggle && <div className="u-disc-b">{children}</div>}
    </div>
  )
}
