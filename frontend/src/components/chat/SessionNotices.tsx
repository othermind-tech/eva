import { AlertTriangle, X } from 'lucide-react'
import { useSessionStore } from '@/store/sessionStore'

// Messages about session settings that were changed for the user (a reasoning level the model does
// not offer, a setting the server adjusted). Shown at the top of the chat area so it is visible in
// every view, including the full-screen panels. Dismissed by the X; replaced when the model changes.
export default function SessionNotices() {
  const notices      = useSessionStore(s => s.notices)
  const clearNotices = useSessionStore(s => s.clearNotices)
  if (notices.length === 0) return null

  return (
    <div
      role="status"
      style={{
        display: 'flex', alignItems: 'flex-start', gap: 8, margin: '8px 16px 0', padding: '7px 10px',
        borderRadius: 'var(--r-ctl)', background: 'color-mix(in srgb, var(--warn) 7%, transparent)', border: '1px solid color-mix(in srgb, var(--warn) 25%, transparent)',
        color: 'var(--warn)', fontSize: 'var(--fs-xs)', flexShrink: 0,
      }}
    >
      <AlertTriangle size={12} style={{ flexShrink: 0, marginTop: 2 }} />
      <div style={{ flex: 1, minWidth: 0 }}>
        {notices.map(n => <div key={n}>{n}</div>)}
      </div>
      <button className="icon-btn" style={{ width: 20, height: 20, flexShrink: 0 }} onClick={clearNotices} title="Dismiss">
        <X size={12} />
      </button>
    </div>
  )
}
