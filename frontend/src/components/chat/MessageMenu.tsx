import type { ReactNode } from 'react'
import { History, GitFork, Layers, MoreHorizontal } from 'lucide-react'
import { IconButton, Menu, MenuItem } from '@/ui'

// The ⋯ menu on a user message (TR-08): Rewind, Fork and Summarize from here. All three work on the turn that
// starts at this message, which is why the menu is only on user messages (a live reply has no backend id yet).
export default function MessageMenu({
  onRewind, onFork, onSummarize,
}: { onRewind?: () => void; onFork?: () => void; onSummarize?: () => void }) {
  const items: { label: string; hint: string; icon: ReactNode; run?: () => void }[] = [
    { label: 'Rewind to before this message', hint: 'Choose what to put back', icon: <History size={14} />, run: onRewind },
    { label: 'Fork from here', hint: 'New conversation, this one stays', icon: <GitFork size={14} />, run: onFork },
    { label: 'Summarize from here', hint: 'Messages stay, EVA reads a summary', icon: <Layers size={14} />, run: onSummarize },
  ]
  const shown = items.filter(i => i.run)
  if (shown.length === 0) return null
  return (
    <Menu align="start" width={280} trigger={<IconButton label="More actions"><MoreHorizontal size={14} /></IconButton>}>
      {shown.map(i => (
        <MenuItem key={i.label} icon={i.icon} onSelect={() => i.run?.()}>
          {i.label}
          <span className="u-faint" style={{ display: 'block', fontSize: 'var(--fs-xs)' }}>{i.hint}</span>
        </MenuItem>
      ))}
    </Menu>
  )
}
