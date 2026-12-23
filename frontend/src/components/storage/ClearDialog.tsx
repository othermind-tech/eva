import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Loader2, Trash2 } from 'lucide-react'
import { storageApi } from '@/api/storage'
import { formatBytes } from '@/lib/utils'
import type { ClearPreview, ClearRequest, ClearResult } from '@/types/api'
import { Button, Dialog } from '@/ui'
import { errText } from './format'

// H-01 — clear scratch files (what runs wrote while working) or restore points (before-images for a rewind), for one chat or for everything older
// than N days. Always a preview first (what, how much, the server's notes), then a confirmation; it deletes for good. Messages, chats and the
// user's project files are never touched. A chat with a response in progress is skipped by the server.

export default function ClearDialog({ title, request, onClose, onDone }: { title: string; request: ClearRequest | null; onClose: () => void; onDone: () => void }) {
  const qc = useQueryClient()
  const [preview, setPreview] = useState<ClearPreview | null>(null)
  const [result, setResult] = useState<ClearResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [working, setWorking] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!request) return
    let cancelled = false
    setPreview(null); setResult(null); setError(null); setLoading(true)
    storageApi.clearPreview(request)
      .then(p => { if (!cancelled) setPreview(p) })
      .catch(e => { if (!cancelled) setError(errText(e, 'Could not check what would be cleared.')) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [request])

  const confirm = async () => {
    if (!request) return
    setWorking(true); setError(null)
    try {
      const r = await storageApi.clear(request)
      setResult(r)
      void qc.invalidateQueries({ queryKey: ['storage-account'] })
      onDone()
    } catch (e) { setError(errText(e, 'Could not clear.')) } finally { setWorking(false) }
  }

  const close = () => { if (!working) onClose() }
  const nothing = preview !== null && preview.items.length === 0
  const daemons = preview?.items.filter(i => i.name?.startsWith('Daemon ')).length ?? 0     // the server names a daemon "Daemon <name>"
  const chats = (preview?.items.length ?? 0) - daemons
  const who = [chats ? `${chats} ${chats === 1 ? 'chat' : 'chats'}` : null, daemons ? `${daemons} ${daemons === 1 ? 'daemon' : 'daemons'}` : null].filter(Boolean).join(' and ')

  return (
    <Dialog open={request !== null} onOpenChange={o => { if (!o) close() }} tone="bad" icon={<Trash2 size={14} />} width={480}
      title={title} description={result ? undefined : 'This deletes for good'}
      footer={result || nothing ? <><span className="u-grow" /><Button onClick={close}>Close</Button></> : <>
        <Button onClick={close} disabled={working}>Cancel</Button>
        <span className="u-grow" />
        <Button variant="danger" loading={working} disabled={!preview || nothing || loading} onClick={() => { void confirm() }}><Trash2 size={14} /> Delete for good</Button>
      </>}>
      {loading && <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> Checking what would be cleared…</p>}
      {nothing && <p className="u-lead">There is nothing to clear.</p>}
      {preview && !nothing && !result && (
        <>
          <p className="u-lead">{who}, {preview.truncated ? 'at least ' : ''}{formatBytes(preview.total_bytes)} in {preview.total_files} {preview.total_files === 1 ? 'file' : 'files'}.</p>
          {preview.notes.map(n => <div key={n} className="u-inline-note u-warn" role="note">{n}</div>)}
          {preview.skipped_running.length > 0 && <div className="u-inline-note" role="note">{preview.skipped_running.length} {preview.skipped_running.length === 1 ? 'chat has' : 'chats have'} a response in progress and will be left alone. Stop it or wait, then try again.</div>}
          {preview.items.length > 1 && (
            <div className="u-del-list">
              {preview.items.slice(0, 50).map(i => (
                <div key={i.conversation_id} className="u-chk">
                  <span className="u-grow u-del-name">{i.name || 'Untitled chat'}</span>
                  <span className="u-help">{formatBytes((i.scratch?.bytes ?? 0) + (i.restore_points?.bytes ?? 0))}</span>
                </div>
              ))}
            </div>
          )}
        </>
      )}
      {result && (
        <>
          <p className="u-lead">{formatBytes(result.bytes_freed)} freed, {result.files_removed} {result.files_removed === 1 ? 'file' : 'files'} removed.</p>
          {result.skipped_running.length > 0 && <div className="u-inline-note" role="note">{result.skipped_running.length} {result.skipped_running.length === 1 ? 'chat was' : 'chats were'} skipped because a response was in progress.</div>}
          {result.had_errors && <div className="u-inline-note u-warn" role="note">Some files could not be removed. Try again later.</div>}
        </>
      )}
      {error && <div className="u-inline-note u-bad" role="alert">{error}</div>}
    </Dialog>
  )
}
