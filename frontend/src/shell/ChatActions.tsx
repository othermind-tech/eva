import { useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Brain, FileJson, FileText, FolderOpen, FolderPlus, Loader2, MoreHorizontal, Pencil, Trash2 } from 'lucide-react'
import { conversationsApi, exportConversation, type ExportFormat } from '@/api/conversations'
import { projectsApi, type Project } from '@/api/projects'
import { useDeleteConversation } from '@/components/chat/DeleteConversation'
import { useChatStore } from '@/store/chatStore'
import { extractErrorDetail } from '@/lib/errors'
import type { Conversation, PromoteAttachResponse } from '@/types/api'
import { Badge, Button, Dialog, IconButton, Menu, MenuItem, MenuSeparator, Textarea } from '@/ui'

const PROMPT_MAX = 2000
const PROMPT_WARN = 1800

/**
 * The one menu of chat actions, used on a row in the sidebar and in the top bar: rename, instructions for this chat, move to project, export, delete.
 * (The old top-bar menu listed Duplicate, Promote and Delete but only Rename did anything; now they all work, and it is the same menu in both places.)
 */
export default function ChatActions({ conv, onRename, trigger, onDeleted }: {
  conv: Conversation
  onRename: () => void
  trigger?: ReactNode
  onDeleted?: () => void
}) {
  const [dialog, setDialog] = useState<'prompt' | 'project' | null>(null)
  const [promptVal, setPromptVal] = useState(conv.system_prompt ?? '')
  const [exporting, setExporting] = useState<ExportFormat | null>(null)
  const queryClient = useQueryClient()
  const activeConversationId = useChatStore(s => s.activeConversationId)
  const setActiveConversation = useChatStore(s => s.setActiveConversation)
  const setActiveExecution = useChatStore(s => s.setActiveExecution)
  const clearMessages = useChatStore(s => s.clearMessages)

  const { data: projects = [] } = useQuery<Project[]>({ queryKey: ['projects'], queryFn: projectsApi.list, staleTime: 60_000, enabled: dialog === 'project' })

  const refresh = () => { queryClient.invalidateQueries({ queryKey: ['conversations'] }); queryClient.invalidateQueries({ queryKey: ['conversation', conv.id] }) }
  const { mutate: savePrompt } = useMutation({ mutationFn: (prompt: string) => conversationsApi.setSystemPrompt(conv.id, prompt), onSuccess: () => { refresh(); setDialog(null) } })
  // DB-05: asks what to do with the library files only this conversation used, unless there are none or the user already chose
  const { start: deleteConv, dialog: deleteDialog } = useDeleteConversation({
    onDeleted: () => { refresh(); if (activeConversationId === conv.id) { clearMessages(); setActiveConversation(null); setActiveExecution(null) } onDeleted?.() },
  })
  // The chat leaves this list once it is in a project, taking this dialog with it: so the result is shown first, the lists refreshed on close.
  const [moved, setMoved] = useState<PromoteAttachResponse | null>(null)
  const [moveError, setMoveError] = useState<string | null>(null)
  const { mutate: promoteConv, isPending: moving } = useMutation({
    mutationFn: (projectId: string) => conversationsApi.promote(conv.id, projectId),
    onMutate: () => setMoveError(null),
    onSuccess: r => {
      const a = r as PromoteAttachResponse
      if ((a.files_moved ?? 0) > 0 || (a.left?.length ?? 0) > 0) setMoved(a)
      else { refresh(); setDialog(null) }
    },
    onError: e => setMoveError(extractErrorDetail(e, 'Could not move the chat.')),
  })
  const closeMove = () => { if (moving) return; if (moved) refresh(); setMoved(null); setMoveError(null); setDialog(null) }

  const doExport = async (format: ExportFormat) => {
    if (exporting) return
    setExporting(format)
    try { await exportConversation(conv.id, format) } catch { /* the export helper reports its own failures */ } finally { setExporting(null) }
  }

  const over = promptVal.length > PROMPT_MAX
  const warn = promptVal.length > PROMPT_WARN
  const active = projects.filter(p => p.status === 'active')

  return (
    <>
      <Menu align="end" width={240} trigger={trigger ?? <IconButton label="Chat actions" className="u-more">{exporting ? <Loader2 size={14} className="u-spin" /> : <MoreHorizontal size={14} />}</IconButton>}>
        <MenuItem icon={<Pencil size={14} />} onSelect={onRename}>Rename</MenuItem>
        <MenuItem icon={<Brain size={14} />} onSelect={() => { setPromptVal(conv.system_prompt ?? ''); setDialog('prompt') }}>Instructions for this chat</MenuItem>
        <MenuItem icon={<FolderPlus size={14} />} onSelect={() => setDialog('project')}>Move to project…</MenuItem>
        <MenuSeparator />
        <MenuItem icon={<FileJson size={14} />} onSelect={() => doExport('json')} disabled={!!exporting}>Export as JSON</MenuItem>
        <MenuItem icon={<FileText size={14} />} onSelect={() => doExport('markdown')} disabled={!!exporting}>Export as Markdown</MenuItem>
        <MenuItem icon={<FileText size={14} />} onSelect={() => doExport('text')} disabled={!!exporting}>Export as text</MenuItem>
        <MenuSeparator />
        <MenuItem danger icon={<Trash2 size={14} />} onSelect={() => deleteConv({ id: conv.id, title: conv.title })}>Delete</MenuItem>
      </Menu>

      {deleteDialog}

      <Dialog open={dialog === 'prompt'} onOpenChange={o => !o && setDialog(null)} title="Instructions for this chat" description="Extra guidance EVA follows in this conversation only." icon={<Brain size={14} />}
        footer={<>
          <Button variant="danger" onClick={() => savePrompt('')}>Clear</Button>
          <span className="u-grow" />
          <Button onClick={() => setDialog(null)}>Cancel</Button>
          <Button variant="primary" disabled={over} onClick={() => savePrompt(promptVal.trim())}>Save</Button>
        </>}>
        <Textarea rows={6} value={promptVal} aria-label="Instructions" onChange={e => setPromptVal(e.target.value.slice(0, PROMPT_MAX))} style={{ borderColor: over ? 'var(--bad)' : warn ? 'var(--warn)' : undefined }} />
        <div style={{ textAlign: 'right', marginTop: 4, fontSize: 'var(--fs-xs)', color: warn ? 'var(--warn)' : 'var(--text-3)' }}>{promptVal.length} / {PROMPT_MAX}</div>
      </Dialog>

      <Dialog open={dialog === 'project'} onOpenChange={o => !o && closeMove()} title={moved ? 'Chat moved' : 'Move to project'} description={moved ? undefined : 'Choose the project this chat should belong to.'} icon={<FolderPlus size={14} />}
        footer={<><span className="u-grow" /><Button onClick={closeMove} disabled={moving}>{moved ? 'Close' : 'Cancel'}</Button></>}>
        {moved ? <MoveResult r={moved} /> : (
          <>
            {moveError && <div className="u-inline-note u-bad" role="alert">{moveError}</div>}
            {active.length === 0 ? <div className="u-faint">No active projects found</div> : active.map(p => (
              <button key={p.id} type="button" className="u-pick" disabled={moving} onClick={() => promoteConv(p.id)}><FolderOpen size={14} /> <span className="u-grow">{p.name}</span> <Badge tone="ok">{p.status}</Badge></button>
            ))}
          </>
        )}
      </Dialog>
    </>
  )
}

/** What a move did with the chat's files. After the move they are the project's files. */
function MoveResult({ r }: { r: PromoteAttachResponse }) {
  const n = r.files_moved ?? 0
  return (
    <>
      {n > 0 && <p className="u-lead">Moved {n} {n === 1 ? 'file' : 'files'} into the project folder.</p>}
      {(r.renamed?.length ?? 0) > 0 && (
        <>
          <p className="u-help">Renamed, because the name was taken:</p>
          <ul className="u-move-list">{r.renamed!.map(x => <li key={x.to}>{x.from} → {x.to}</li>)}</ul>
        </>
      )}
      {(r.left?.length ?? 0) > 0 && (
        <div className="u-inline-note u-warn" role="note">
          <div>Not put in the project folder:</div>
          <ul className="u-move-list">{r.left!.map(x => <li key={x.name}><b>{x.name}</b>: {x.why}</li>)}</ul>
        </div>
      )}
    </>
  )
}
