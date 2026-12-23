import { ListChecks } from 'lucide-react'
import { countable, doneCount } from '@/lib/tasks'
import { usePanelRequest } from '@/store/panelStore'
import { Badge, EmptyState } from '@/ui'
import DelegationThread from './DelegationThread'
import SubagentsCard from './SubagentsCard'
import TaskChecklist from './TaskChecklist'
import { useRunDelegations } from './useRunDelegations'
import { useRunTasks } from './useRunTasks'
import { useOnProjectPage } from './chatOnScreen'

// The "Run" tab of the right-hand panel: what the latest run of this conversation is doing. The Progress card (the main agent's checklist, or the plan's
// steps in a plan run), the Subagents card (one row per delegation, nested), and, when one is chosen, that delegation's thread.
export default function RunPanel() {
  const { list, running } = useRunTasks()
  const d = useRunDelegations()
  const selected = usePanelRequest(s => s.delegation)
  const onProjectPage = useOnProjectPage()
  const chosen = selected ? d.all.find(r => r.key === selected) : undefined

  if (onProjectPage) {
    return <EmptyState icon={<ListChecks aria-hidden />} title="No chat open">Open one of the project’s chats to see its checklist and subagents.</EmptyState>
  }

  if (chosen) return <DelegationThread row={chosen} />

  if (!list && d.all.length === 0) {
    return (
      <EmptyState icon={<ListChecks aria-hidden />} title="Nothing to show yet">
        A job with several steps shows its list here as it works, and so does every subagent it hands work to. A short question has neither.
      </EmptyState>
    )
  }

  const total = list ? countable(list.items).length : 0
  const done = list ? doneCount(list.items) : 0
  const open = list?.items.some(i => i.status === 'pending' || i.status === 'in_progress') ?? false
  const state = running ? 'Working' : open ? 'Stopped' : done === total ? 'Done' : 'Finished'

  return (
    <div className="u-run">
      {list && (
        <section className="u-run-card" aria-label="Progress">
          <div className="u-run-head">
            <h3>{list.source === 'plan' ? 'Plan' : 'Progress'}</h3>
            <span className="u-grow" />
            <Badge tone={state === 'Working' ? 'accent' : state === 'Done' ? 'ok' : 'warn'}>{state}</Badge>
            <span className="u-d">{done} of {total}</span>
          </div>
          <div className="u-run-bar" role="progressbar" aria-valuemin={0} aria-valuemax={total} aria-valuenow={done} aria-label="Steps done">
            <span style={{ width: `${total ? (done / total) * 100 : 0}%` }} />
          </div>
          <TaskChecklist items={list.items} />
        </section>
      )}
      {d.all.length > 0 && <SubagentsCard d={d} />}
    </div>
  )
}
