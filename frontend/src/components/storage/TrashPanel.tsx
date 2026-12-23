import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2, RotateCcw, Trash2 } from 'lucide-react'
import { storageApi } from '@/api/storage'
import { serverTime } from '@/lib/serverTime'
import { formatBytes, formatDate } from '@/lib/utils'
import type { TrashItem } from '@/types/api'
import { Badge, Button, Dialog, EmptyState, IconButton, List, ListRow } from '@/ui'
import { errText } from './format'

// P-21 — the trash. What the cleaner moves to the trash can be put back for a few days (`kept_for_days`); after that a daily purge removes it
// (the purge events refresh this list). Restore never overwrites: a 409 means something with the same name is there again, and the message says so.
// A chat that comes back does not get its links to library files, its saved plans or scheduled wakeups, or the detail of its runs.

type Ask = { kind: 'restore' | 'remove'; item: TrashItem } | { kind: 'empty' } | null

// B-101: a chat's working files that were moved here because nothing had happened for a long time (`kind: "chat_files"`). The title is the
// chat's name, "Daemon <name>" for a daemon, or "Files of a deleted chat" when nothing claims them: the wording follows it.
const idleWhose = (i: TrashItem): 'chat' | 'daemon' | null => (i.title.startsWith('Daemon ') ? 'daemon' : i.title === 'Files of a deleted chat' ? null : 'chat')
const idleReason = (i: TrashItem): string => { const who = idleWhose(i); return who ? `Removed because the ${who} was idle` : 'Removed because they were idle' }
// P-27: a run's scratch space (throwaway files; not the chat's working files). The model cleared it, or the chat was idle for 7 days.
// `extra.reason` is the backend's word for it; until the list sends `extra` (2026-12-07 it does not), the documented titles tell the two apart:
// "Scratch files" (the model cleared it) and "Scratch files of <chat>" (expired).
const scratchWhy = (i: TrashItem): 'model' | 'expired' | null => {
  const r = i.extra?.reason
  if (r === 'cleared by the model') return 'model'
  if (r === 'expired') return 'expired'
  return i.title === 'Scratch files' ? 'model' : i.title.startsWith('Scratch files of ') ? 'expired' : null
}
const scratchReason = (i: TrashItem): string | null => { const w = scratchWhy(i); return w === 'model' ? 'Cleared by the model' : w === 'expired' ? 'Removed because the chat was idle' : null }
// P-29: a child chat its parent removed once the work was in (needs `extra`, which the trash list does not send yet: no line until then)
const reasonOf = (i: TrashItem): string | null => (i.kind === 'chat_files' ? idleReason(i) : i.kind === 'scratch' ? scratchReason(i)
  : i.kind === 'conversation' && i.extra?.reason === 'removed by its parent' ? 'Removed by its parent chat' : null)

export default function TrashPanel() {
  const qc = useQueryClient()
  const { data, isLoading, isError, error, refetch } = useQuery({ queryKey: ['cleanup-trash'], queryFn: storageApi.trash, staleTime: 0 })
  const [ask, setAsk] = useState<Ask>(null)
  const [working, setWorking] = useState(false)
  const [message, setMessage] = useState<string | null>(null)

  const close = () => { if (!working) { setAsk(null); setMessage(null) } }
  const confirm = async () => {
    if (!ask) return
    setWorking(true); setMessage(null)
    try {
      if (ask.kind === 'restore') await storageApi.restore(ask.item.id)
      else if (ask.kind === 'remove') await storageApi.removeFromTrash(ask.item.id)
      else await storageApi.emptyTrash()
      void qc.invalidateQueries({ queryKey: ['storage-account'] }); await refetch()
      setAsk(null)
    } catch (e) {
      // 404: gone or expired; 409: something is in the way. The server's message is plain words.
      setMessage(errText(e, 'That did not work.'))
      void refetch()
    } finally { setWorking(false) }
  }

  const items = data?.items ?? []
  const isChat = (i: TrashItem) => i.kind === 'conversation'   // a real chat; leftovers of deleted chats have their own kind

  return (
    <div className="u-clean">
      {isLoading && <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> Loading…</p>}
      {isError && <div className="u-inline-note u-bad" role="alert">{errText(error, 'Could not load the trash.')} <Button size="sm" onClick={() => { void refetch() }}>Try again</Button></div>}

      {data && (
        <>
          <div className="u-stor-bar-head">
            <span className="u-help">{items.length === 0 ? 'The trash is empty.' : `${items.length} ${items.length === 1 ? 'item' : 'items'}, ${formatBytes(data.total_bytes)} of ${formatBytes(data.cap_bytes)}.`} Items are kept for {data.kept_for_days} days, then removed.</span>
            <span className="u-grow" />
            <Button size="sm" disabled={items.length === 0} onClick={() => { setMessage(null); setAsk({ kind: 'empty' }) }}><Trash2 size={13} /> Empty trash</Button>
          </div>
          <p className="u-help">{data.last_purge ? `Last automatic clearing ${formatDate(serverTime(data.last_purge.at).toISOString())}: ${data.last_purge.items} ${data.last_purge.items === 1 ? 'item' : 'items'}, ${formatBytes(data.last_purge.bytes)} freed${data.last_purge.failed ? `, ${data.last_purge.failed} could not be removed` : ''}.` : 'Nothing has been cleared automatically yet.'}</p>

          {items.length === 0 && <EmptyState icon={<Trash2 aria-hidden />} title="The trash is empty">What the cleaner moves to the trash waits here for {data.kept_for_days} days.</EmptyState>}

          {items.length > 0 && (
            <List>
              {items.map(i => (
                <ListRow key={i.id}>
                  <div className="u-grow"><div className="u-t u-lib-name">{i.title}</div><div className="u-d">{formatBytes(i.bytes)} · {i.files} {i.files === 1 ? 'file' : 'files'}{reasonOf(i) ? ` · ${reasonOf(i)}` : ''}</div></div>
                  <Badge tone={i.days_left <= 1 ? 'warn' : undefined}>{i.days_left <= 0 ? 'Expires today' : `${i.days_left} ${i.days_left === 1 ? 'day' : 'days'} left`}</Badge>
                  <Button size="sm" onClick={() => { setMessage(null); setAsk({ kind: 'restore', item: i }) }}><RotateCcw size={13} /> Restore</Button>
                  <IconButton label={`Delete ${i.title} now`} onClick={() => { setMessage(null); setAsk({ kind: 'remove', item: i }) }}><Trash2 size={14} /></IconButton>
                </ListRow>
              ))}
            </List>
          )}
        </>
      )}

      <Dialog open={ask !== null} onOpenChange={o => { if (!o) close() }} tone={ask?.kind === 'restore' ? undefined : 'bad'} icon={ask?.kind === 'restore' ? <RotateCcw size={14} /> : <Trash2 size={14} />} width={440}
        title={ask?.kind === 'restore' ? `Restore “${ask.item.title}”?` : ask?.kind === 'remove' ? `Delete “${ask.item.title}” now?` : 'Empty the trash?'}
        description={ask?.kind === 'restore' ? undefined : 'This cannot be undone'}
        footer={<>
          <Button onClick={close} disabled={working}>Cancel</Button>
          <span className="u-grow" />
          <Button variant={ask?.kind === 'restore' ? 'primary' : 'danger'} loading={working} onClick={() => { void confirm() }}>{ask?.kind === 'restore' ? 'Restore' : ask?.kind === 'remove' ? 'Delete now' : 'Empty trash'}</Button>
        </>}>
        {ask?.kind === 'restore' && (
          <>
            <p className="u-lead">It is put back where it was. Nothing is overwritten: if something with the same name is there again, the restore stops and says so.</p>
            {ask.item.kind === 'chat_files' && <p className="u-help">{idleWhose(ask.item) ? `The ${idleWhose(ask.item)}’s files are put back.` : 'The files are put back.'}</p>}
            {isChat(ask.item) && <div className="u-inline-note u-warn" role="note">A chat comes back with its messages and working files. It does not get back its links to library files, its saved plans or scheduled wakeups, or the detail of its runs (their cost stays in your totals).</div>}
          </>
        )}
        {ask?.kind === 'remove' && <p className="u-lead">{formatBytes(ask.item.bytes)} are removed for good. You will not be able to restore it.</p>}
        {ask?.kind === 'empty' && <p className="u-lead">Everything in the trash ({items.length} {items.length === 1 ? 'item' : 'items'}, {formatBytes(data?.total_bytes)}) is removed for good, before its days are up.</p>}
        {message && <div className="u-inline-note u-bad" role="alert">{message}</div>}
      </Dialog>
    </div>
  )
}
