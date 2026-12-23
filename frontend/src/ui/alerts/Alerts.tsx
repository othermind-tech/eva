import { AlertTriangle, Check, X } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Button, IconButton } from '../Button'
import { Collapsible, EmptyState } from '../Display'
import { runAlertAction, useAlerts, type AlertItem } from './alertStore'

/** One alert as a card. `variant` decides the little differences: a floating card has a close button, the Alerts tab does not. */
export function AlertCard({ alert, variant, className }: { alert: AlertItem; variant: 'floating' | 'listed' | 'locked'; className?: string }) {
  const hideToast = useAlerts(s => s.hideToast)
  const Icon = alert.icon ?? AlertTriangle
  const clickable = !!alert.onActivate
  return (
    <div
      className={cn('u-acard', alert.tone === 'bad' && 'u-bad', className)}
      role={variant === 'locked' ? 'alert' : 'group'}
      aria-label={alert.title}
      onClick={clickable ? alert.onActivate : undefined}
      style={clickable ? { cursor: 'pointer' } : undefined}
    >
      <span className="u-aico"><Icon size={14} /></span>
      <div className="u-grow">
        <div className="u-atitle">{alert.title}</div>
        {alert.text && <div className="u-adesc">{alert.text}</div>}
        {alert.actions && alert.actions.length > 0 && (
          <div className="u-aact">
            {alert.actions.map(a => (
              <Button key={a.label} size="sm" variant={a.primary ? 'primary' : 'default'} onClick={e => { e.stopPropagation(); runAlertAction(alert, a) }}>{a.label}</Button>
            ))}
          </div>
        )}
      </div>
      {variant === 'floating' && <IconButton label="Close" onClick={e => { e.stopPropagation(); hideToast(alert.id) }}><X size={14} /></IconButton>}
    </div>
  )
}

/** The floating stack, top right: the locked backend card (always on top, never closes) and any new alerts. Mount once in the app shell. */
export function AlertHost() {
  const { alerts, toasts, locked, pauseToast, resumeToast } = useAlerts()
  const live = toasts.map(id => alerts.find(a => a.id === id)).filter((a): a is AlertItem => !!a)
  if (!locked && live.length === 0) return null
  return (
    <div className="u-atoasts" aria-live="polite">
      {locked && (
        <div className="u-atoast u-locked">
          <AlertCard alert={locked} variant="locked" />
        </div>
      )}
      {live.map(a => (
        <div key={a.id} className={cn('u-atoast', a.sticky && 'u-sticky')} style={{ ['--ms' as string]: '8000ms' }} onMouseEnter={() => pauseToast(a.id)} onMouseLeave={() => resumeToast(a.id)} onFocus={() => pauseToast(a.id)} onBlur={() => resumeToast(a.id)}>
          <AlertCard alert={a} variant="floating" />
        </div>
      ))}
    </div>
  )
}

/** The header chip: one pill with the number of listed alerts (amber, red when any is a problem). Hidden when there are none. */
export function AlertChip({ onClick, expanded }: { onClick: () => void; expanded: boolean }) {
  const alerts = useAlerts(s => s.alerts)
  if (alerts.length === 0) return null
  const bad = alerts.some(a => a.tone === 'bad')
  return (
    <button type="button" className="u-achip" aria-expanded={expanded} onClick={onClick}>
      <span className={cn('u-dot', bad ? 'u-bad' : 'u-warn')} aria-hidden />
      {alerts.length} alert{alerts.length === 1 ? '' : 's'}
    </button>
  )
}

/** The Alerts tab of the right panel: "Needs your decision" and "Problems", each collapsible. */
export function AlertsTab() {
  const alerts = useAlerts(s => s.alerts)
  const decide = alerts.filter(a => a.group === 'decision')
  const problems = alerts.filter(a => a.group !== 'decision')
  if (alerts.length === 0) return <EmptyState icon={<Check />} title="No alerts">Everything is fine.</EmptyState>
  return (
    <div className="u-plist">
      {decide.length > 0 && (
        <Collapsible title="Needs your decision" count={decide.length}>
          {decide.map(a => <AlertCard key={a.id} alert={a} variant="listed" className="u-in-list" />)}
        </Collapsible>
      )}
      {problems.length > 0 && (
        <Collapsible title="Problems" count={problems.length}>
          {problems.map(a => <AlertCard key={a.id} alert={a} variant="listed" className="u-in-list" />)}
        </Collapsible>
      )}
      <div className="u-pfoot u-faint">Alerts clear themselves when the cause is gone</div>
    </div>
  )
}
