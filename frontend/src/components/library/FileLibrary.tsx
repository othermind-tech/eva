import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { FileText, Image as ImageIcon, Loader2, Trash2 } from 'lucide-react'
import { attachmentsApi } from '@/api/attachments'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'
import { serverTime } from '@/lib/serverTime'
import { formatBytes, formatDate } from '@/lib/utils'
import type { AttachmentResponse } from '@/types/api'
import { Badge, Button, Dialog, EmptyState, IconButton, List, ListRow } from '@/ui'

// DB-05 — the file library: every file the user has added to a chat or a project. A conversation only links to a file, so deleting a conversation
// can leave files behind; this is where they are seen and deleted. `linked_conversations` is how many conversations use a file (0 = nothing does).
// Deleting a file does not touch the conversations that used it: text already injected stays; an image is no longer shown to the model on later turns.

const used = (f: AttachmentResponse) => f.linked_conversations ?? 0
const offline = "Couldn't reach the server. Check your connection and try again."
const text = (e: unknown, fallback: string) => (isUnreachableError(e) ? offline : extractErrorDetail(e, fallback))

export default function FileLibrary() {
  const qc = useQueryClient()
  const { data, isLoading, isError, error, refetch } = useQuery({ queryKey: ['attachments', 'library'], queryFn: () => attachmentsApi.list(), staleTime: 0 })
  const [target, setTarget] = useState<AttachmentResponse | 'unused' | null>(null)
  const [working, setWorking] = useState(false)
  const [message, setMessage] = useState<string | null>(null)

  const files = [...(data ?? [])].sort((a, b) => (b.created_at ?? '').localeCompare(a.created_at ?? ''))
  const unused = files.filter(f => used(f) === 0)
  const unusedBytes = unused.reduce((n, f) => n + (f.size_bytes ?? 0), 0)
  const totalBytes = files.reduce((n, f) => n + (f.size_bytes ?? 0), 0)

  const close = () => { if (!working) { setTarget(null); setMessage(null) } }
  const refresh = () => { void qc.invalidateQueries({ queryKey: ['attachments'] }); void qc.invalidateQueries({ queryKey: ['conversation-attachments'] }) }

  const confirm = async () => {
    if (!target) return
    setWorking(true); setMessage(null)
    const list = target === 'unused' ? unused : [target]
    let failed = 0
    let lastError: unknown = null
    for (const f of list) {
      try { await attachmentsApi.remove(f.attachment_id) } catch (e) { failed++; lastError = e }
    }
    setWorking(false); refresh()
    if (failed === 0) { setTarget(null); return }
    setMessage(list.length === 1 ? text(lastError, 'Could not delete the file.') : `${failed} of ${list.length} files could not be deleted. ${text(lastError, '')}`.trim())
  }

  const one = target && target !== 'unused' ? target : null

  return (
    <div className="u-view">
      <div className="u-page">
        <h1>File library</h1>
        <p className="u-help">Files you added to chats and projects. A conversation only uses a file, so deleting a conversation can leave its files here.</p>

        {isLoading && <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> Loading…</p>}
        {isError && <div className="u-inline-note u-bad" role="alert">{text(error, 'Could not load the file library.')} <Button size="sm" onClick={() => { void refetch() }}>Try again</Button></div>}

        {data && files.length === 0 && <EmptyState icon={<FileText aria-hidden />} title="No files yet">Files you add to a chat or a project appear here.</EmptyState>}

        {files.length > 0 && (
          <>
            <div className="u-lib-bar">
              <span className="u-help">{files.length} {files.length === 1 ? 'file' : 'files'} · {formatBytes(totalBytes)}{unused.length > 0 ? ` · ${unused.length} not used by any conversation` : ''}</span>
              <span className="u-grow" />
              <Button size="sm" disabled={unused.length === 0} onClick={() => { setMessage(null); setTarget('unused') }}><Trash2 size={13} /> Delete unused files</Button>
            </div>
            <List>
              {files.map(f => (
                <ListRow key={f.attachment_id}>
                  <span className="u-i" aria-hidden>{f.attachment_type === 'image' ? <ImageIcon size={16} /> : <FileText size={16} />}</span>
                  <div className="u-grow">
                    <div className="u-t u-lib-name">{f.filename || 'Unnamed file'}</div>
                    <div className="u-d">{formatBytes(f.size_bytes)}{f.created_at ? ` · ${formatDate(serverTime(f.created_at).toISOString())}` : ''}{f.project_id ? ' · in a project' : ''}</div>
                  </div>
                  {used(f) > 0 ? <Badge>{`Used in ${used(f)} ${used(f) === 1 ? 'conversation' : 'conversations'}`}</Badge> : <Badge tone="warn">Not used</Badge>}
                  <IconButton label={`Delete ${f.filename || 'file'}`} onClick={() => { setMessage(null); setTarget(f) }}><Trash2 size={14} /></IconButton>
                </ListRow>
              ))}
            </List>
          </>
        )}
      </div>

      <Dialog open={target !== null} onOpenChange={o => { if (!o) close() }} tone="bad" icon={<Trash2 size={14} />} width={440}
        title={target === 'unused' ? `Delete ${unused.length} unused ${unused.length === 1 ? 'file' : 'files'}?` : `Delete "${one?.filename || 'this file'}"?`}
        description="This cannot be undone"
        footer={<>
          <Button onClick={close} disabled={working}>Cancel</Button>
          <span className="u-grow" />
          <Button variant="danger" loading={working} onClick={() => { void confirm() }}><Trash2 size={14} /> Delete</Button>
        </>}>
        {target === 'unused' ? (
          <p className="u-lead">{unused.length} {unused.length === 1 ? 'file' : 'files'} that no conversation uses, {formatBytes(unusedBytes)} in all, will be removed from your file library.</p>
        ) : one && (
          <>
            <p className="u-lead">{formatBytes(one.size_bytes)} will be removed from your file library.</p>
            {used(one) > 0 && (
              <div className="u-inline-note u-warn" role="note">
                {used(one)} {used(one) === 1 ? 'conversation uses' : 'conversations use'} this file. The text already added to {used(one) === 1 ? 'it' : 'them'} stays, but an image will no longer be shown to the model on later turns.
              </div>
            )}
          </>
        )}
        {message && <div className="u-inline-note u-bad" role="alert">{message}</div>}
      </Dialog>
    </div>
  )
}
