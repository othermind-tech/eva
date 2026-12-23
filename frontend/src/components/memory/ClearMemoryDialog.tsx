import { useState } from 'react'
import { Trash2 } from 'lucide-react'
import { extractErrorDetail } from '@/lib/errors'
import { Button, Dialog } from '@/ui'

/** The confirmation before a bulk clear of memory (all user facts, or everything in one agent's scope). It cannot be undone, so it says so. */
export function ClearMemoryDialog({ open, title, text, confirmLabel, onConfirm, onClose }: {
  open: boolean
  title: string
  text: string
  confirmLabel: string
  /** resolves when the memory is cleared; a refusal keeps the dialog open with the server's reason */
  onConfirm: () => Promise<unknown>
  onClose: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const close = () => { if (!busy) { setError(null); onClose() } }
  const go = async () => {
    setBusy(true); setError(null)
    try { await onConfirm(); onClose() }
    catch (err) { setError(extractErrorDetail(err, 'It could not be cleared. Try again.')) }
    finally { setBusy(false) }
  }
  return (
    <Dialog open={open} onOpenChange={o => { if (!o) close() }} tone="bad" icon={<Trash2 size={14} />} width={440}
      title={title} description="This cannot be undone"
      footer={<>
        <Button onClick={close} disabled={busy}>Cancel</Button>
        <span className="u-grow" />
        <Button variant="danger" loading={busy} onClick={() => void go()}><Trash2 size={14} /> {confirmLabel}</Button>
      </>}>
      <p className="u-lead">{text}</p>
      {error && <p className="u-help" style={{ color: 'var(--bad)' }}>{error}</p>}
    </Dialog>
  )
}
