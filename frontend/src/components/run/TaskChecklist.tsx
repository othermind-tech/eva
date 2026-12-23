import { Check, CircleDashed, CircleSlash, Loader2, Minus, X } from 'lucide-react'
import type { TaskItem, TaskStatus } from '@/types/api'
import { statusWord } from '@/lib/tasks'

// T-04 — one checklist. Every status has its own icon AND, when it is not obvious, a word ("failed", "not finished"): colour never carries the
// meaning alone. A dropped item (the model decided not to do it) is struck through.
function Mark({ status }: { status: TaskStatus }) {
  switch (status) {
    case 'in_progress':  return <Loader2 size={14} className="u-spin u-task-ic u-task-run" aria-hidden />
    case 'done':         return <Check size={14} className="u-task-ic u-task-ok" aria-hidden />
    case 'failed':       return <X size={14} className="u-task-ic u-task-bad" aria-hidden />
    case 'skipped':      return <Minus size={14} className="u-task-ic" aria-hidden />
    case 'dropped':      return <CircleSlash size={14} className="u-task-ic" aria-hidden />
    case 'not_finished': return <CircleDashed size={14} className="u-task-ic u-task-warn" aria-hidden />
    default:             return <span className="u-task-dot u-task-ic" aria-hidden />
  }
}

export default function TaskChecklist({ items }: { items: TaskItem[] }) {
  return (
    <ul className="u-tasks" aria-label="Checklist">
      {items.map(i => {
        const word = statusWord(i.status)
        return (
          <li key={String(i.id)} className={`u-task u-task-${i.status}`} aria-current={i.status === 'in_progress' ? 'step' : undefined}>
            <Mark status={i.status} />
            <span className="u-task-t">{i.title}</span>
            {word && <span className="u-task-w">{word}</span>}
          </li>
        )
      })}
    </ul>
  )
}
