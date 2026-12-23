import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { PauseCircle, Trash2 } from 'lucide-react'
import { daemonsApi } from '@/api/daemons'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'
import { Button, Dialog } from '@/ui'

// Deleting a daemon now also deletes the record of its runs (backend, 2026-12-01): its settings AND its history go, and it cannot be
// undone (what the runs cost stays in the usage totals). A user who only wants it to stop running should pause it, which keeps the
// history, so the dialog says so and offers Pause instead. Used by the daemon list, a project's daemons and the daemon's own page.
export default function DeleteDaemonDialog({ open, name, paused, deleting, onDelete, onClose }: {
  open: boolean
  name: string
  /** Already paused: Pause instead is not offered (it would do nothing). */
  paused?: boolean
  deleting?: boolean
  onDelete: () => void
  onClose: () => void
}) {
  const qc = useQueryClient()
  const [error, setError] = useState<string | null>(null)

  const { mutate: pause, isPending: pausing } = useMutation({
    mutationFn: () => daemonsApi.pause(name),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['daemons'] })
      void qc.invalidateQueries({ queryKey: ['daemon', name] })
      setError(null)
      onClose()
    },
    onError: e => setError(isUnreachableError(e) ? "Couldn't reach the server. Check your connection and try again." : extractErrorDetail(e, 'Could not pause the daemon.')),
  })

  const busy = !!deleting || pausing
  const close = () => { setError(null); onClose() }

  return (
    <Dialog open={open} onOpenChange={o => { if (!o && !busy) close() }} tone="bad" icon={<Trash2 size={14} />} width={440}
      title={`Delete "${name}"?`}
      description="This cannot be undone"
      footer={<>
        <Button onClick={close} disabled={busy}>Cancel</Button>
        <span className="u-grow" />
        {!paused && <Button onClick={() => { setError(null); pause() }} disabled={busy} loading={pausing}><PauseCircle size={14} /> Pause instead</Button>}
        <Button variant="danger" onClick={() => { setError(null); onDelete() }} disabled={busy} loading={!!deleting}><Trash2 size={14} /> Delete</Button>
      </>}>
      <p className="u-lead">The daemon&rsquo;s settings and the record of its past runs will be removed. What those runs cost stays in your usage totals.</p>
      <p className="u-help">
        {paused
          ? 'It is paused now, so it is not running. Delete it only if you do not need its history.'
          : 'To stop it running but keep its history, pause it instead. You can resume it later.'}
      </p>
      {error && <div className="u-inline-note u-bad" role="alert">{error}</div>}
    </Dialog>
  )
}
