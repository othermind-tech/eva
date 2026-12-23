import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2, MessageSquare, Plus, Search } from 'lucide-react'
import { conversationsApi } from '@/api/conversations'
import { projectsApi, type Project } from '@/api/projects'
import { useChatStore } from '@/store/chatStore'
import { useLoadConversationMessages } from '@/hooks/useLoadConversationMessages'
import { RENAME_FOCUS_DELAY_MS } from '@/lib/constants'
import type { Conversation } from '@/types/api'
import { SearchBox } from '@/ui'
import ChatActions from './ChatActions'
import FilterPopover from './FilterPopover'
import { DEFAULT_FILTER, GROUP_LABELS, GROUP_ORDER, applyFilters, dateGroup, isFilterActive, relativeDate, type DateGroup, type FilterState } from './lists'

/** The chat list in the sidebar: search, new chat, filter, date groups, and the per-chat actions (rename, system prompt, promote, export, delete). */
export default function ChatList({ onNavigate }: { onNavigate?: () => void }) {
  const [search, setSearch] = useState('')
  const [filters, setFilters] = useState<FilterState>(DEFAULT_FILTER)
  const clearMessages = useChatStore(s => s.clearMessages)
  const setActiveConversation = useChatStore(s => s.setActiveConversation)
  const setActiveExecution = useChatStore(s => s.setActiveExecution)
  const setViewConversation = useChatStore(s => s.setViewConversation)

  const { data: conversations = [], isLoading } = useQuery({ queryKey: ['conversations'], queryFn: conversationsApi.list, staleTime: Infinity })
  const { data: projects = [] } = useQuery<Project[]>({ queryKey: ['projects'], queryFn: projectsApi.list, staleTime: 60_000 })

  const startNew = () => {
    setViewConversation()
    clearMessages()
    setActiveConversation(null)
    setActiveExecution(null)
    onNavigate?.()
  }

  const q = search.trim().toLowerCase()
  const standalone = conversations.filter(c => !c.project_id)   // chats inside a project live under that project
  const matched = q ? standalone.filter(c => (c.title ?? '').toLowerCase().includes(q)) : standalone
  const filtered = applyFilters(matched, filters, { updated: c => c.updated_at ?? c.created_at, created: c => c.created_at, name: c => c.title ?? '' })
  const grouped = filtered.reduce<Record<DateGroup, Conversation[]>>((acc, c) => { (acc[dateGroup(c.updated_at)] ??= []).push(c); return acc }, {} as Record<DateGroup, Conversation[]>)

  return (
    <>
      <div className="u-sb-actions">
        <button type="button" className="u-sb-new" onClick={startNew}><Plus size={16} /> New chat</button>
        <div className="u-row">
          <SearchBox className="u-grow" icon={<Search size={14} />} placeholder="Search chats" value={search} onChange={e => setSearch(e.target.value)} aria-label="Search chats" />
          <FilterPopover label="Filter chats" filters={filters} onChange={setFilters} active={isFilterActive(filters, false)} withStatus={false} />
        </div>
      </div>
      <div className="u-sb-list">
        {isLoading ? (
          <div style={{ display: 'grid', placeItems: 'center', padding: 32 }}><Loader2 size={16} className="u-spin u-faint" /></div>
        ) : filtered.length === 0 ? (
          <div className="u-faint" style={{ padding: '24px 12px', fontSize: 'var(--fs-sm)', textAlign: 'center' }}>
            {q ? <>No chats match “{search}”</> : 'No conversations yet'}
          </div>
        ) : q ? (
          <>
            <div className="u-sb-group">Results · {filtered.length}</div>
            {filtered.map(c => <ChatRow key={c.id} conv={c} projects={projects} onNavigate={onNavigate} />)}
          </>
        ) : (
          GROUP_ORDER.map(g => grouped[g]?.length ? (
            <div key={g}>
              <div className="u-sb-group">{GROUP_LABELS[g]}</div>
              {grouped[g].map(c => <ChatRow key={c.id} conv={c} projects={projects} onNavigate={onNavigate} />)}
            </div>
          ) : null)
        )}
      </div>
    </>
  )
}

function ChatRow({ conv, onNavigate }: { conv: Conversation; projects?: Project[]; onNavigate?: () => void }) {
  const [renaming, setRenaming] = useState(false)
  const [draft, setDraft] = useState(conv.title ?? '')
  const renameRef = useRef<HTMLInputElement>(null)
  const queryClient = useQueryClient()

  const activeConversationId = useChatStore(s => s.activeConversationId)
  const viewMode = useChatStore(s => s.viewMode)
  const loadConversationMessages = useLoadConversationMessages()

  const isActive = conv.id === activeConversationId && viewMode === 'conversation'
  useEffect(() => { setDraft(conv.title ?? '') }, [conv.title])

  const { mutate: renameConv } = useMutation({
    mutationFn: ({ id, title }: { id: string; title: string }) => conversationsApi.rename(id, title),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['conversations'] }); setRenaming(false) },
  })

  const select = () => {
    if (renaming) return
    onNavigate?.()
    if (conv.id === activeConversationId && viewMode === 'conversation') return
    void loadConversationMessages(conv.id)
  }
  const commitRename = () => {
    const t = draft.trim()
    if (t && t !== conv.title) renameConv({ id: conv.id, title: t })
    else setRenaming(false)
  }
  const startRename = () => { setRenaming(true); setTimeout(() => renameRef.current?.select(), RENAME_FOCUS_DELAY_MS) }

  return (
    <div className="u-chat-row" aria-current={isActive || undefined}>
      {renaming ? (
        <>
          <MessageSquare size={14} aria-hidden />
          <input ref={renameRef} className="u-field u-grow" style={{ height: 26, minWidth: 0 }} value={draft} autoFocus aria-label="Chat title"
            onChange={e => setDraft(e.target.value)} onClick={e => e.stopPropagation()} onBlur={commitRename}
            onKeyDown={e => { if (e.key === 'Enter') commitRename(); if (e.key === 'Escape') { setDraft(conv.title ?? ''); setRenaming(false) } }} />
        </>
      ) : (
        <button type="button" className="u-chat-main" onClick={select}>
          <MessageSquare size={14} aria-hidden />
          <span className="u-grow u-trunc">{conv.title || 'Untitled'}</span>
          <span className="u-faint u-rdate">{relativeDate(conv.updated_at)}</span>
        </button>
      )}
      {!renaming && <ChatActions conv={conv} onRename={startRename} />}
    </div>
  )
}
