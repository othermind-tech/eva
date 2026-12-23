import { useState } from 'react'
import { Bell, X } from 'lucide-react'
import { executionsApi } from '@/api/executions'
import { useLoadConversationMessages } from '@/hooks/useLoadConversationMessages'
import { useChatStore } from '@/store/chatStore'
import { useNotificationStore, type Notification } from '@/store/notificationStore'
import { useReviewApproval } from '@/hooks/useDaemonApprovals'
import type { AppEvent, EvtDaemonCancelled, EvtDaemonCompleted, EvtDaemonFailed, EvtExecutionAwaitingApproval, EvtExecutionFailed, EvtProcessCrashed, EvtProcessStopped, EvtProviderFallbackPromoted, EvtTrashPurgeFinished, EvtTrashPurgeStarted } from '@/types/api'
import { Button, Chip, Collapsible, EmptyState, IconButton } from '@/ui'
import { lateText } from '@/components/daemons/daemonFormat'

type Tone = 'ok' | 'bad' | 'warn' | 'acc' | 'info'
const TONE_VAR: Record<Tone, string> = { ok: 'var(--ok)', bad: 'var(--bad)', warn: 'var(--warn)', acc: 'var(--accent)', info: 'var(--text-3)' }

function toneOf(evt: AppEvent): Tone {
  switch (evt.event) {
    case 'daemon.completed': case 'cleanup.trash_purge_finished': return 'ok'
    case 'daemon.failed': case 'process.crashed': case 'execution.failed': return 'bad'
    case 'daemon.triggered': return 'acc'
    case 'provider.fallback_promoted': case 'execution.awaiting_approval': case 'daemon.cancelled': return 'warn'
    default: return 'info'
  }
}

function labelOf(evt: AppEvent): string {
  switch (evt.event) {
    case 'daemon.completed': return 'Daemon completed'
    case 'daemon.failed': return 'Daemon failed'
    case 'daemon.triggered': return evt.start === 'queued' ? 'Queued run started' : 'Scheduled run started'
    case 'execution.completed': return 'Execution completed'
    case 'process.stopped': return 'Background process stopped'
    case 'process.crashed': return 'Background process crashed'
    case 'execution.failed': return 'Execution failed'
    case 'provider.fallback_promoted': return 'Using a fallback provider'
    case 'execution.awaiting_approval': return 'Waiting for your approval'
    case 'daemon.cancelled': return 'Daemon cancelled'
    case 'cleanup.trash_purge_started': return 'Clearing the trash'
    case 'cleanup.trash_purge_finished': return 'Trash cleared'
    default: return 'Event'
  }
}

function detailOf(evt: AppEvent): string {
  switch (evt.event) {
    case 'daemon.completed': case 'daemon.failed': case 'daemon.triggered': case 'daemon.cancelled': return evt.daemon_name
    case 'execution.awaiting_approval': return evt.daemon_name ?? ''
    case 'execution.completed': return evt.execution_id
    case 'process.stopped': case 'process.crashed': return (evt as EvtProcessStopped | EvtProcessCrashed).execution_id
    // A full sentence when the server sent one (shown in the text below); otherwise the id.
    case 'execution.failed': return (evt as EvtExecutionFailed).summary ? '' : (evt as EvtExecutionFailed).execution_id
    default: return ''
  }
}

function relativeTime(ts: Date): string {
  const sec = Math.floor((Date.now() - ts.getTime()) / 1000)
  if (sec < 60) return `${sec}s ago`
  const min = Math.floor(sec / 60)
  if (min < 60) return `${min}m ago`
  const hr = Math.floor(min / 60)
  if (hr < 24) return `${hr}h ago`
  return `${Math.floor(hr / 24)}d ago`
}
const ageHours = (ts: Date) => (Date.now() - ts.getTime()) / 3_600_000

type Filter = 'all' | 'problems' | 'daemons' | 'runs'
const FILTERS: { id: Filter; label: string; test: (e: AppEvent) => boolean }[] = [
  { id: 'all', label: 'All', test: () => true },
  { id: 'problems', label: 'Problems', test: e => toneOf(e) === 'bad' || toneOf(e) === 'warn' },
  { id: 'daemons', label: 'Daemons', test: e => e.event.startsWith('daemon.') || e.event === 'execution.awaiting_approval' },
  { id: 'runs', label: 'Runs', test: e => e.event.startsWith('execution.') || e.event.startsWith('process.') },
]

/** Notifications: what happened while you were away. Rows open the thing they are about; chips filter; groups collapse. */
export default function NotificationsTab() {
  const notifications = useNotificationStore(s => s.notifications)
  const remove = useNotificationStore(s => s.remove)
  const clear = useNotificationStore(s => s.clear)
  const setViewDaemon = useChatStore(s => s.setViewDaemon)
  const loadConversationMessages = useLoadConversationMessages()
  const { review } = useReviewApproval()
  const [filter, setFilter] = useState<Filter>('all')
  const [opening, setOpening] = useState<string | null>(null)

  const shown = notifications.filter(n => FILTERS.find(f => f.id === filter)!.test(n.event))
  const recent = shown.filter(n => ageHours(n.ts) < 24)
  const earlier = shown.filter(n => ageHours(n.ts) >= 24)

  /** Opens what the notification is about: a daemon run, or the chat a run belongs to. Fallback and process events only carry the run id, so the chat is looked up from it. */
  const open = async (n: Notification) => {
    const evt = n.event
    // A daemon run that waits: open its question (the daemon has no chat to open)
    if (evt.event === 'execution.awaiting_approval') {
      void review({ executionId: evt.execution_id, conversationId: evt.conversation_id, token: evt.approval_token })
      return
    }
    if (evt.event.startsWith('daemon.')) {
      const e = evt as EvtDaemonCompleted | EvtDaemonFailed
      setViewDaemon(e.daemon_name, e.execution_id ?? null)
      return
    }
    const execId = (evt as { execution_id?: string }).execution_id
    let convId = (evt as { conversation_id?: string }).conversation_id
    if (!convId && execId) {
      setOpening(n.id)
      try { convId = (await executionsApi.getStatus(execId)).conversation_id ?? undefined } catch { /* the run is gone: nothing to open */ } finally { setOpening(null) }
    }
    if (convId) void loadConversationMessages(convId)
  }

  const row = (n: Notification) => {
    const evt = n.event
    const summary = evt.event === 'daemon.completed' || evt.event === 'process.stopped' || evt.event === 'process.crashed'
      ? (evt as EvtDaemonCompleted | EvtProcessStopped | EvtProcessCrashed).summary
      : evt.event === 'cleanup.trash_purge_started' || evt.event === 'cleanup.trash_purge_finished'
        ? (evt as EvtTrashPurgeStarted | EvtTrashPurgeFinished).summary
      : evt.event === 'daemon.triggered'
        ? (evt.late_seconds ? `It started ${lateText(evt.late_seconds)} late: EVA was not running at its time.` : undefined)
      : evt.event === 'execution.failed' || evt.event === 'provider.fallback_promoted' || evt.event === 'execution.awaiting_approval' || evt.event === 'daemon.cancelled'
        ? (evt as EvtExecutionFailed | EvtProviderFallbackPromoted | EvtExecutionAwaitingApproval | EvtDaemonCancelled).summary
        : undefined
    const error = evt.event === 'daemon.failed' ? (evt as EvtDaemonFailed).error : undefined
    return (
      <div key={n.id} className="u-nrow">
        <button type="button" className="u-nmain" onClick={() => open(n)} aria-busy={opening === n.id}>
          <span className="u-ndot" style={{ background: TONE_VAR[toneOf(evt)] }} aria-hidden />
          <span className="u-grow">
            <span className="u-nt">{labelOf(evt)}</span>
            {detailOf(evt) && <span className="u-nd u-mono u-trunc" style={{ display: 'block' }}>{detailOf(evt)}</span>}
            {summary && <span className="u-nx" style={{ display: 'block' }}>{summary}</span>}
            {error && <span className="u-nx" style={{ display: 'block', color: 'var(--bad)' }}>{error}</span>}
            <span className="u-nago" style={{ display: 'block' }}>{relativeTime(n.ts)}</span>
          </span>
        </button>
        <IconButton label="Dismiss notification" className="u-ndis" onClick={() => remove(n.id)}><X size={14} /></IconButton>
      </div>
    )
  }

  return (
    <div className="u-plist">
      <div className="u-row" style={{ padding: '10px 12px', flexWrap: 'wrap' }}>
        {FILTERS.map(f => <Chip key={f.id} accent={filter === f.id} aria-pressed={filter === f.id} onClick={() => setFilter(f.id)}>{f.label}</Chip>)}
        <span className="u-grow" />
        {notifications.length > 0 && <Button size="sm" variant="ghost" onClick={clear}>Clear all</Button>}
      </div>
      {shown.length === 0 ? (
        <EmptyState icon={<Bell />} title={notifications.length === 0 ? 'No notifications' : 'Nothing matches this filter'}>
          {notifications.length === 0 ? 'Daemon runs, failures and fallbacks show up here.' : undefined}
        </EmptyState>
      ) : (
        <>
          {recent.length > 0 && <Collapsible title="Last 24 hours" count={recent.length}>{recent.map(row)}</Collapsible>}
          {earlier.length > 0 && <Collapsible title="Earlier" count={earlier.length}>{earlier.map(row)}</Collapsible>}
        </>
      )}
    </div>
  )
}
