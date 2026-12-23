import { create } from 'zustand'
import type { ComponentType } from 'react'
import { notifyDesktop } from '@/lib/desktopNotify'

/* One alert model for the whole app.
   - A new alert appears first as a floating card and leaves by itself after TOAST_MS (the timer pauses while the pointer is on it)
     or at once when the user acts on it or closes it.
   - The alert itself stays in the Alerts tab, and in the header chip's count, until it is resolved (the user decided, or the cause is gone).
   - The "backend unreachable" alert is different: it is `locked` (cannot be closed), is not listed in the Alerts tab and does not count in the chip.
     Whoever raises it must call `setLocked(null)` when the backend answers again (the health check already running in the app does). */

export const TOAST_MS = 8000
export const MAX_TOASTS = 3

export type AlertTone = 'warn' | 'bad'
export type AlertGroup = 'decision' | 'problem'

export interface AlertAction {
  label: string
  onClick: () => void
  primary?: boolean
  /** The action settles the alert (a decision was made): it leaves the Alerts tab. Navigation-only actions leave this off. */
  resolves?: boolean
}

export interface AlertItem {
  id: string
  tone: AlertTone
  icon?: ComponentType<{ size?: number }>
  title: string
  text?: string
  actions?: AlertAction[]
  group?: AlertGroup
  /** The floating card stays until the user closes it or acts on it (it is still listed and counted afterwards). */
  sticky?: boolean
  /** Something waits for the user: also raise a desktop banner when the alert is new and EVA is not in front. */
  desktop?: boolean
  /** A whole-card click target (for example "API key needed" opens Settings > API keys). */
  onActivate?: () => void
}

interface AlertState {
  alerts: AlertItem[]
  toasts: string[]
  locked: AlertItem | null
  raise: (a: AlertItem, opts?: { toast?: boolean }) => void
  resolve: (id: string) => void
  hideToast: (id: string) => void
  pauseToast: (id: string) => void
  resumeToast: (id: string) => void
  setLocked: (a: AlertItem | null) => void
}

const timers = new Map<string, ReturnType<typeof setTimeout>>()
const stop = (id: string) => { const t = timers.get(id); if (t) clearTimeout(t); timers.delete(id) }

export const useAlerts = create<AlertState>((set, get) => {
  const sticky = (id: string) => !!get().alerts.find(a => a.id === id)?.sticky
  const start = (id: string) => { stop(id); if (!sticky(id)) timers.set(id, setTimeout(() => get().hideToast(id), TOAST_MS)) }
  return {
    alerts: [],
    toasts: [],
    locked: null,
    raise: (a, opts) => {
      const exists = get().alerts.some(x => x.id === a.id)
      set(s => ({ alerts: exists ? s.alerts.map(x => (x.id === a.id ? a : x)) : [...s.alerts, a] }))
      if (!exists && a.desktop) notifyDesktop(a.id, a.title, a.text)
      // An alert that is already listed does not pop up again every time its source re-reports it.
      if (!exists && opts?.toast !== false) {
        // newer cards push older ones out, but never a sticky one
        set(s => ({ toasts: [a.id, ...s.toasts.filter(x => x !== a.id)].filter((x, i) => i < MAX_TOASTS || sticky(x)) }))
        start(a.id)
      }
    },
    resolve: id => { stop(id); set(s => ({ alerts: s.alerts.filter(x => x.id !== id), toasts: s.toasts.filter(x => x !== id) })) },
    hideToast: id => { stop(id); set(s => ({ toasts: s.toasts.filter(x => x !== id) })) },
    pauseToast: id => stop(id),
    resumeToast: id => { if (get().toasts.includes(id)) start(id) },
    setLocked: a => set({ locked: a }),
  }
})

/** Run an action from a card: closes the floating card, and resolves the alert when the action settles it. */
export function runAlertAction(alert: AlertItem, action: AlertAction) {
  const { hideToast, resolve } = useAlerts.getState()
  hideToast(alert.id)
  action.onClick()
  if (action.resolves) resolve(alert.id)
}
