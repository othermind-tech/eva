import { useEffect, useRef, useState, type ReactNode } from 'react'
import { CheckCircle2, ChevronDown, Loader2 } from 'lucide-react'
import { useSessionStore } from '@/store/sessionStore'
import { useSettings } from './settingsStore'

/** Page frame inside the Settings dialog: title, one-line lead, and (for pages that edit the chat/session defaults) the autosave status. */
export function Page({ title, lead, session, children }: { title: string; lead?: ReactNode; session?: boolean; children: ReactNode }) {
  const focusRow = useSettings(s => s.focusRow)
  const clearFocusRow = useSettings(s => s.clearFocusRow)
  const ref = useRef<HTMLDivElement>(null)

  // Coming from search: scroll to the row and flash it.
  useEffect(() => {
    if (!focusRow || !ref.current) return
    const el = ref.current.querySelector<HTMLElement>(`[data-row="${focusRow}"]`)
    if (el) {
      // A row inside a collapsed section: open the section first.
      const head = el.closest('.u-sset')?.querySelector<HTMLElement>('.u-sset-h')
      if (head?.getAttribute('aria-expanded') === 'false') head.click()
      setTimeout(() => { el.scrollIntoView({ block: 'center' }); el.classList.add('u-flash'); setTimeout(() => el.classList.remove('u-flash'), 1600) }, 60)
    }
    clearFocusRow()
  }, [focusRow, clearFocusRow])

  return (
    <div ref={ref}>
      <div className="u-row" style={{ alignItems: 'flex-start' }}>
        <h2 className="u-grow">{title}</h2>
        {session && <SessionSaveStatus />}
      </div>
      {lead && <p className="u-lead">{lead}</p>}
      {children}
    </div>
  )
}

/** "Saving… / Saved": the session settings are saved to the server by a hook that runs for the whole app session; this only shows its status. */
export function SessionSaveStatus() {
  const status = useSessionStore(s => s.saveStatus)
  if (status === 'idle') return null
  return (
    <span className="u-row u-faint" style={{ fontSize: 'var(--fs-xs)', color: status === 'saved' ? 'var(--ok)' : undefined }} role="status">
      {status === 'saving' ? <><Loader2 size={12} className="u-spin" /> Saving…</> : <><CheckCircle2 size={12} /> Saved</>}
    </span>
  )
}

/** A heading for a group of settings that is not collapsible (short groups). */
export const SectionTitle = ({ children }: { children: ReactNode }) => <h3 className="u-sset-t u-sset-plain">{children}</h3>

/** A collapsible group of settings: a clear heading with a chevron and an optional summary. The content stays mounted so search can jump into it. */
export function Section({ title, summary, defaultOpen = true, children }: { title: ReactNode; summary?: ReactNode; defaultOpen?: boolean; children: ReactNode }) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <section className="u-sset">
      <button type="button" className="u-sset-h" aria-expanded={open} onClick={() => setOpen(o => !o)}>
        <ChevronDown size={16} className="u-chev" aria-hidden />
        <span className="u-sset-t">{title}</span>
        {summary && <span className="u-sset-s">{summary}</span>}
      </button>
      <div className="u-sset-b" hidden={!open}>{children}</div>
    </section>
  )
}
