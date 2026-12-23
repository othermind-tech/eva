import { Check, ChevronUp, CircleDashed, Loader2 } from 'lucide-react'
import { countable, currentItem, doneCount } from '@/lib/tasks'
import { usePanelRequest } from '@/store/panelStore'
import { useRunTasks } from './useRunTasks'

// A strip above the composer: the current step of the run and "3 of 5". Shown while the run works, and afterwards only when it ended with something
// not done (so a finished, complete list does not stay on the screen). A click opens the Run tab of the right-hand panel.
export default function RunStrip() {
  const { list, running } = useRunTasks()
  const open = usePanelRequest(s => s.open)
  if (!list) return null

  const total = countable(list.items).length
  const done = doneCount(list.items)
  const unfinished = list.items.some(i => i.status !== 'done' && i.status !== 'dropped' && i.status !== 'skipped')     // skipped on purpose is not unfinished
  if (!running && !unfinished) return null
  if (total === 0) return null

  const now = currentItem(list.items)
  const Icon = running ? Loader2 : unfinished ? CircleDashed : Check
  const failed = list.items.some(i => i.status === 'failed')
  const text = running ? (now?.title ?? 'Working…') : failed ? 'A step failed' : 'The run ended before everything was done'

  return (
    <button type="button" className="u-run-strip" onClick={() => open('run')} aria-label={`Checklist: ${done} of ${total} done. Open the run panel`}>
      <Icon size={14} className={running ? 'u-spin u-task-run' : 'u-task-warn'} aria-hidden />
      <span className="u-run-strip-t">{text}</span>
      <span className="u-d">{done} of {total}</span>
      <ChevronUp size={14} aria-hidden />
    </button>
  )
}
