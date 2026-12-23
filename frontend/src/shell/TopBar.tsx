import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Bell, Bot, Check, Clock, FolderOpen, ListChecks, Loader2, Menu as MenuIcon, MoreHorizontal, PanelRight, Wallet, X } from 'lucide-react'
import { conversationsApi } from '@/api/conversations'
import { projectsApi } from '@/api/projects'
import { useChatStore, type ViewMode } from '@/store/chatStore'
import { useNotificationStore } from '@/store/notificationStore'
import { useSessionStore } from '@/store/sessionStore'
import { useProviderBalance } from '@/hooks/useProviderBalance'
import { describeBalance, formatClock } from '@/lib/balance'
import { truncate } from '@/lib/utils'
import { Badge, AlertChip, Chip, IconButton, Input } from '@/ui'
import { ExecutionBadge } from '@/components/chat/ExecutionBadge'
import ChatActions from './ChatActions'
import { CAPABILITY_MODES } from './CapsNav'
import type { PanelTab } from './RightPanel'
import { useRunTasks } from '@/components/run/useRunTasks'
import { useChatOpen } from '@/components/run/chatOnScreen'
import { useRunDelegations } from '@/components/run/useRunDelegations'
import { countable, doneCount } from '@/lib/tasks'

const TITLES: Partial<Record<ViewMode, string>> = {
  memory: 'Memory', rag: 'Knowledge base', skills: 'Skills', agents: 'Sub-agents', daemons: 'Daemons', scripts: 'Scripts', mcp: 'MCP servers', hooks: 'Hooks',
  settings: 'Tools', analytics: 'Usage and cost', docs: 'Documentation', library: 'File library', storage: 'Storage and cleanup', welcome: 'About EVA', projects: 'Projects',
}

/** The left side of the bar: the chat title (click to rename) with its project and a "Thinking" badge, the chat actions, or the name of the page. */
function Title() {
  const viewMode = useChatStore(s => s.viewMode)
  const activeConversationId = useChatStore(s => s.activeConversationId)
  const activeViewTarget = useChatStore(s => s.activeViewTarget)
  const isStreaming = useChatStore(s => s.isStreaming)
  const queryClient = useQueryClient()
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)

  const isChat = viewMode === 'conversation'
  const { data: conversation } = useQuery({ queryKey: ['conversation', activeConversationId], queryFn: () => conversationsApi.get(activeConversationId!), enabled: !!activeConversationId && isChat })
  const { data: projects = [] } = useQuery({ queryKey: ['projects'], queryFn: projectsApi.list, staleTime: 60_000, enabled: isChat })
  const projectName = conversation?.project_id ? projects.find(p => p.id === conversation.project_id)?.name : undefined

  const { mutate: save, isPending: saving } = useMutation({
    mutationFn: (title: string) => conversationsApi.rename(activeConversationId!, title),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['conversation', activeConversationId] }); queryClient.invalidateQueries({ queryKey: ['conversations'] }); setEditing(false) },
  })
  const start = () => { if (!conversation) return; setDraft(conversation.title ?? ''); setEditing(true); setTimeout(() => inputRef.current?.select(), 0) }
  const commit = () => { const t = draft.trim(); if (!t || t === conversation?.title) setEditing(false); else save(t) }

  if (viewMode === 'daemon') return <><Clock size={15} aria-hidden style={{ color: 'var(--accent)' }} /><span className="u-title u-trunc">{activeViewTarget?.name ?? 'Daemon'}</span><Badge tone="accent">DAEMON</Badge></>
  if (viewMode === 'agent') return <><Bot size={15} aria-hidden style={{ color: 'var(--neural)' }} /><span className="u-title u-trunc">{activeViewTarget?.name ?? 'Agent'}</span><Badge>SUBAGENT</Badge></>
  if (!isChat) return <span className="u-title u-trunc">{CAPABILITY_MODES.has(viewMode) ? 'Capabilities' : TITLES[viewMode] ?? ''}</span>

  return (
    <>
      {editing ? (
        <span className="u-row" style={{ minWidth: 0 }}>
          <Input ref={inputRef} value={draft} autoFocus disabled={saving} aria-label="Chat title" onChange={e => setDraft(e.target.value)}
            onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); commit() } if (e.key === 'Escape') setEditing(false) }} style={{ minWidth: 0, width: 260, height: 30 }} />
          <IconButton label="Save title" onClick={commit} disabled={saving}>{saving ? <Loader2 size={14} className="u-spin" /> : <Check size={14} />}</IconButton>
          <IconButton label="Cancel" onClick={() => setEditing(false)}><X size={14} /></IconButton>
        </span>
      ) : (
        <button type="button" className="u-title u-trunc u-title-btn" onClick={activeConversationId ? start : undefined} title={activeConversationId ? 'Click to rename' : undefined}>
          {conversation?.title ? truncate(conversation.title, 52) : activeConversationId ? 'Untitled' : 'New chat'}
        </button>
      )}
      {projectName && !editing && <Badge tone="ok"><FolderOpen size={12} /> {truncate(projectName, 20)}</Badge>}
      {isStreaming && <ExecutionBadge />}
      {conversation && !editing && (
        <ChatActions conv={conversation} onRename={start} trigger={<IconButton label="Chat actions"><MoreHorizontal size={16} /></IconButton>} />
      )}
    </>
  )
}

/** The remaining credit on the provider the chat uses (only providers that have a balance lookup show one). */
function Balance() {
  const provider = useSessionStore(s => s.config.provider)
  const { data, isError } = useProviderBalance(provider)
  const view = data ? describeBalance(data, isError) : null
  if (!view) return null
  const clock = formatClock(data?.as_of ?? null)
  const title = [...view.lines, clock ? `As of ${clock}${view.outOfDate ? ' (out of date: the provider could not be reached just now)' : ''}` : null].filter(Boolean).join('\n')
  const low = view.tone === 'low'
  return (
    <Chip className="u-hide-narrow" title={title || undefined} tabIndex={-1} style={{ cursor: 'default', color: low ? 'var(--bad)' : undefined, borderColor: low ? 'color-mix(in srgb, var(--bad) 40%, transparent)' : undefined, opacity: view.outOfDate ? 0.6 : 1 }}>
      <Wallet size={13} aria-hidden /> <span className="u-mono u-trunc" style={{ maxWidth: 110 }}>{view.headline}</span>{view.outOfDate && <span className="u-faint">old</span>}
    </Chip>
  )
}

/** The slim bar above the main area: sidebar button (narrow windows), where you are, and the controls on the right (balance, alerts, preview, notifications). */
export default function TopBar({ onOpenNav, panelTab, onTogglePanel }: {
  onOpenNav: () => void
  panelTab: PanelTab | null
  onTogglePanel: (tab: PanelTab) => void
}) {
  const viewMode = useChatStore(s => s.viewMode)
  const chatOpen = useChatOpen()
  const previewOpen = useChatStore(s => s.previewOpen)
  const setPreviewOpen = useChatStore(s => s.setPreviewOpen)
  const unread = useNotificationStore(s => s.unreadCount)
  const runTasks = useRunTasks()
  const delegations = useRunDelegations().all
  const runTotal = runTasks.list ? countable(runTasks.list.items).length : 0
  const runDone = runTasks.list ? doneCount(runTasks.list.items) : 0
  const setViewConversation = useChatStore(s => s.setViewConversation)
  // Full-page views (Capabilities, Documentation, About, Usage) always have a way back to the chat.
  const canGoBack = CAPABILITY_MODES.has(viewMode) || viewMode === 'docs' || viewMode === 'library' || viewMode === 'storage' || viewMode === 'welcome' || viewMode === 'analytics'

  return (
    <header className="u-topbar">
      <IconButton label="Open sidebar" className="u-nav-btn" onClick={onOpenNav}><MenuIcon size={18} /></IconButton>
      {canGoBack && <IconButton label="Back to chat" onClick={setViewConversation}><ArrowLeft size={17} /></IconButton>}
      <Title />
      <span className="u-grow" />
      {viewMode === 'conversation' && <Balance />}
      {chatOpen && (runTasks.list || delegations.length > 0) && (
        <IconButton label={runTasks.list ? `Run: ${runDone} of ${runTotal} steps done` : `Run: ${delegations.length} ${delegations.length === 1 ? 'subagent' : 'subagents'}`} pressed={panelTab === 'run'} onClick={() => onTogglePanel('run')}>
          <ListChecks size={17} />
        </IconButton>
      )}
      <AlertChip expanded={panelTab === 'alerts'} onClick={() => onTogglePanel('alerts')} />
      <IconButton label="Preview panel" pressed={previewOpen} onClick={() => setPreviewOpen(!previewOpen)}><PanelRight size={17} /></IconButton>
      <IconButton label={unread > 0 ? `Notifications (${unread})` : 'Notifications'} pressed={panelTab === 'notifications' || panelTab === 'activity'} onClick={() => onTogglePanel('notifications')}>
        <Bell size={17} />
        {unread > 0 && <span className="u-badge-n">{unread > 9 ? '9+' : unread}</span>}
      </IconButton>
    </header>
  )
}
