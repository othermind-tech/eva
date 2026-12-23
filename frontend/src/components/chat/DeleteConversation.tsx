import { useState, type ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Trash2 } from 'lucide-react'
import { conversationsApi } from '@/api/conversations'
import { sessionApi } from '@/api/session'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'
import { formatBytes } from '@/lib/utils'
import type { DeletePreview } from '@/types/api'
import { Button, Dialog, useAlerts } from '@/ui'
import { ChildrenPicker } from './RemovalCard'
import { removalSummary } from '@/lib/removal'

// DB-05 — deleting a conversation. An upload goes into the user's file library and a conversation only links to it, so deleting a conversation
// always left its files behind. Before deleting, ask the server what the conversation links to (GET …/delete-preview):
//   · nothing that only this conversation uses  → delete at once (as before), no question
//   · the user's standing choice is `delete` or `keep` → delete with no body: the server applies the choice
//   · otherwise (`ask`) → this dialog: the files only this conversation uses, unticked, so the safe answer is the default
// A file another conversation also uses is shown greyed and is never deleted from here. An empty `delete_attachment_ids` means "keep every file".
// P-29: a chat that started child chats (one job each, from a task card) always gets the dialog: "Also remove its child chats" is off by default
// (they stay, as before); ticked, it shows the same choices as the model's removal request, and their files join `delete_attachment_ids`.

type Target = { id: string; title?: string | null }

export function useDeleteConversation({ onDeleted }: { onDeleted?: (id: string) => void } = {}): { start: (c: Target) => void; busy: boolean; dialog: ReactNode } {
  const qc = useQueryClient()
  const raise = useAlerts(s => s.raise)
  const [target, setTarget] = useState<Target | null>(null)
  const [preview, setPreview] = useState<DeletePreview | null>(null)
  const [checking, setChecking] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [remember, setRemember] = useState(false)
  const [withChildren, setWithChildren] = useState(false)
  const [kids, setKids] = useState<{ going: number; answer: { remove_set_up: string[]; delete_attachment_ids: string[]; keep_chats: string[] } } | null>(null)

  const close = () => { setTarget(null); setPreview(null); setError(null); setPicked(new Set()); setRemember(false); setWithChildren(false); setKids(null) }
  const text = (e: unknown, fallback: string) => (isUnreachableError(e) ? "Couldn't reach the server. Check your connection and try again." : extractErrorDetail(e, fallback))

  /** `ids` undefined = send no body (the server applies the standing choice, or keeps the files when it is `ask`). */
  const run = async (c: Target, ids: string[] | undefined, alsoRemember?: 'delete' | 'keep', children?: { remove_set_up: string[]; keep_chats: string[] }) => {
    setDeleting(true); setError(null)
    try {
      const res = await conversationsApi.delete(c.id, ids, children)
      if (res.children) {
        const line = removalSummary(res.children)
        const left = (res.children.chats ?? []).filter(x => x.outcome === 'skipped').length
        if (res.children.error) raise({ id: `children-not-removed-${c.id}`, tone: 'warn', group: 'problem', title: 'The conversation was deleted, but its child chats could not be removed.', text: res.children.error })
        else if (line && left) raise({ id: `children-removed-${c.id}`, tone: 'warn', group: 'problem', title: `${line}.`, text: `${left} ${left === 1 ? 'chat was' : 'chats were'} left because a run is going there.` })
      }
      void qc.invalidateQueries({ queryKey: ['conversations'] })
      void qc.invalidateQueries({ queryKey: ['conversation', c.id] })
      void qc.invalidateQueries({ queryKey: ['project-conversations'] })
      void qc.invalidateQueries({ queryKey: ['attachments'] })
      if (alsoRemember) {
        try {
          await sessionApi.updatePermissions({ attachment_delete_choice: alsoRemember })
          void qc.invalidateQueries({ queryKey: ['session-permissions'] })
        } catch (e) {
          raise({ id: 'attachment-choice-not-saved', tone: 'warn', group: 'problem', title: 'The conversation was deleted, but your choice was not saved.', text: text(e, 'You can set it in Settings, Permissions and safety.') })
        }
      }
      if (ids && ids.length > res.deleted_files) {
        raise({ id: `files-kept-${c.id}`, tone: 'warn', group: 'problem', title: `${ids.length - res.deleted_files} of the ${ids.length} chosen files were kept.`, text: 'Another conversation uses them, or they could not be removed. You can delete them from the file library.' })
      }
      close()
      onDeleted?.(c.id)
    } catch (e) {
      setError(text(e, 'Could not delete the conversation.'))
    } finally {
      setDeleting(false)
    }
  }

  const start = (c: Target) => {
    setTarget(c); setChecking(true); setError(null)
    conversationsApi.deletePreview(c.id).then(p => {
      setChecking(false)
      if (!p.children?.chats.length && (p.removable_count === 0 || p.attachment_delete_choice !== 'ask')) { void run(c, undefined) }
      else { setPreview(p); setPicked(new Set()) }
    }).catch(e => { setChecking(false); setError(text(e, 'Could not check which files this conversation uses.')) })
  }

  const open = target !== null && (preview !== null || error !== null)   // while the check runs nothing is shown: a conversation without files is deleted at once
  const removable = preview?.files.filter(f => !f.shared) ?? []
  const shared = preview?.files.filter(f => f.shared) ?? []
  const chosenBytes = removable.filter(f => picked.has(f.attachment_id)).reduce((n, f) => n + (f.size_bytes ?? 0), 0)
  const none = picked.size === 0
  const all = removable.length > 0 && picked.size === removable.length
  const toggle = (id: string) => setPicked(s => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n })
  const title = target?.title || 'this conversation'
  const children = preview?.children?.chats.length ? preview.children : null
  const hasFiles = removable.length + shared.length > 0
  const childFiles = withChildren && kids ? kids.answer.delete_attachment_ids : []

  const dialog = (
    <Dialog open={open} onOpenChange={o => { if (!o && !deleting) close() }} tone="bad" icon={<Trash2 size={14} />} width={480}
      title={`Delete "${title}"?`} description="This cannot be undone"
      footer={<>
        <Button onClick={close} disabled={deleting}>Cancel</Button>
        <span className="u-grow" />
        {error && !preview && target && <Button onClick={() => start(target)} disabled={deleting}>Try again</Button>}
        <Button variant="danger" loading={deleting} disabled={!target}
          onClick={() => {
            if (!target) return
            const fileIds = hasFiles ? [...picked, ...childFiles] : (childFiles.length ? childFiles : undefined)
            void run(target, fileIds, hasFiles && remember && (none || all) ? (all ? 'delete' : 'keep') : undefined,
              withChildren && kids ? { remove_set_up: kids.answer.remove_set_up, keep_chats: kids.answer.keep_chats } : undefined)
          }}>
          <Trash2 size={14} /> {withChildren && kids?.going ? `Delete and remove ${kids.going} child ${kids.going === 1 ? 'chat' : 'chats'}` : picked.size > 0 ? `Delete and remove ${picked.size} ${picked.size === 1 ? 'file' : 'files'}` : 'Delete'}
        </Button>
      </>}>
      <p className="u-lead">The conversation and its messages will be deleted.{preview && hasFiles ? ' The files below were added to your file library for it.' : ''}</p>
      {error && !preview && <p className="u-help">You can still delete it now and keep every file.</p>}
      {preview && hasFiles && (
        <>
          <div className="u-del-head">
            <b>Files only this conversation uses</b>
            <span className="u-grow" />
            <button type="button" className="u-link" onClick={() => setPicked(all ? new Set() : new Set(removable.map(f => f.attachment_id)))}>{all ? 'Select none' : 'Select all'}</button>
          </div>
          <div className="u-del-list">
            {removable.map(f => (
              <label key={f.attachment_id} className="u-chk">
                <input type="checkbox" checked={picked.has(f.attachment_id)} onChange={() => toggle(f.attachment_id)} />
                <span className="u-grow u-del-name">{f.filename || 'Unnamed file'}</span>
                <span className="u-help">{f.attachment_type === 'image' ? 'Image' : 'File'} · {formatBytes(f.size_bytes)}</span>
              </label>
            ))}
          </div>
          <p className="u-help">{picked.size > 0 ? `${picked.size} of ${removable.length} chosen, ${formatBytes(chosenBytes)} will be freed.` : 'None chosen: every file stays in your file library.'}</p>
          {shared.length > 0 && (
            <>
              <div className="u-del-head"><b>Kept</b></div>
              <div className="u-del-list u-del-shared">
                {shared.map(f => (
                  <div key={f.attachment_id} className="u-chk">
                    <span className="u-grow u-del-name">{f.filename || 'Unnamed file'}</span>
                    <span className="u-help">also used by {f.other_conversations} other {f.other_conversations === 1 ? 'conversation' : 'conversations'}</span>
                  </div>
                ))}
              </div>
            </>
          )}
          {(none || all) && (
            <label className="u-chk u-del-remember">
              <input type="checkbox" checked={remember} onChange={e => setRemember(e.target.checked)} />
              <span>{all ? 'Always delete a conversation’s own files with it' : 'Always keep the files when I delete a conversation'} <span className="u-help">(you can change this in Settings, Permissions and safety)</span></span>
            </label>
          )}
        </>
      )}
      {children && (
        <>
          <label className="u-chk u-del-remember">
            <input type="checkbox" checked={withChildren} disabled={deleting} onChange={e => setWithChildren(e.target.checked)} />
            <span>{children.chats.length === 1 ? 'Also remove the chat it started for a job' : `Also remove the ${children.chats.length} chats it started, one job each`} <span className="u-help">{children.chats.length === 1 ? '(otherwise it stays; what it produced stays either way)' : '(otherwise they stay; what they produced stays either way)'}</span></span>
          </label>
          {withChildren && <ChildrenPicker plan={children} disabled={deleting} onChange={setKids} />}
        </>
      )}
      {error && <div className="u-inline-note u-bad" role="alert">{error}</div>}
    </Dialog>
  )

  return { start, busy: checking || deleting, dialog }
}
