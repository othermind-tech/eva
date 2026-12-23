import { X } from 'lucide-react'
import ActivityTab from '@/components/notifications/ActivityTab'
import RunPanel from '@/components/run/RunPanel'
import { useRunTasks } from '@/components/run/useRunTasks'
import { useOnProjectPage } from '@/components/run/chatOnScreen'
import { countable, doneCount } from '@/lib/tasks'
import { useNotificationStore } from '@/store/notificationStore'
import { AlertsTab, IconButton, useAlerts } from '@/ui'
import NotificationsTab from './NotificationsTab'

export type PanelTab = 'run' | 'alerts' | 'notifications' | 'activity'

const TITLES: Record<PanelTab, string> = { run: 'Run', alerts: 'Alerts', notifications: 'Notifications', activity: 'Activity' }

/** The right-hand panel (shared with Preview): Alerts, Notifications and what is running or paused. One at a time. */
export default function RightPanel({ tab, onTab, onClose }: { tab: PanelTab; onTab: (t: PanelTab) => void; onClose: () => void }) {
  const alertCount = useAlerts(s => s.alerts.length)
  const notifCount = useNotificationStore(s => s.notifications.length)

  const { list } = useRunTasks()
  const onProjectPage = useOnProjectPage()
  const runOpen = list && !onProjectPage ? countable(list.items).length - doneCount(list.items) : 0   // steps still to do

  const tabs: { id: PanelTab; count?: number }[] = [{ id: 'run', count: runOpen }, { id: 'alerts', count: alertCount }, { id: 'notifications', count: notifCount }, { id: 'activity' }]

  return (
    <>
      <div className="u-topbar">
        <span className="u-title">{TITLES[tab]}</span>
        <span className="u-grow" />
        <IconButton label={`Close ${TITLES[tab].toLowerCase()}`} onClick={onClose}><X size={16} /></IconButton>
      </div>
      <div className="u-ptabs" role="tablist" aria-label="Panel">
        {tabs.map(t => (
          <button key={t.id} type="button" role="tab" aria-selected={tab === t.id} onClick={() => onTab(t.id)}>
            {TITLES[t.id]}{t.count ? <span className="u-count">{t.count}</span> : null}
          </button>
        ))}
      </div>
      <div className="u-pbodyscroll">
        {tab === 'run' && <RunPanel />}
        {tab === 'alerts' && <AlertsTab />}
        {tab === 'notifications' && <NotificationsTab />}
        {tab === 'activity' && <ActivityTab />}
      </div>
    </>
  )
}
