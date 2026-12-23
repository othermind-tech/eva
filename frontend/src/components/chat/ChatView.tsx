import { Suspense, lazy, useEffect, useRef, useState, useCallback } from 'react'
import { Loader2, ChevronUp, ChevronDown } from 'lucide-react'
import { useChatStore, apiMessagesToUI } from '@/store/chatStore'
import { isPanelViewMode } from './ChatViewModes'
import { useSSE } from '@/hooks/useSSE'
import { conversationsApi } from '@/api/conversations'
import { useAuthStore }    from '@/store/authStore'
import { SCROLL_AT_BOTTOM_PX, SCROLL_DELAY_MS } from '@/lib/constants'
import { useLoadConversationMessages } from '@/hooks/useLoadConversationMessages'
import { useMessageActions } from '@/hooks/useMessageActions'
import MessageList from './MessageList'
import MessageInput from './MessageInput'
import MessageActionsLayer from './MessageActionsLayer'
import SessionNotices from './SessionNotices'
import AgentBrowseCard from '@/components/agents/AgentBrowseCard'
import AgentProfileCard from '@/components/agents/AgentProfileCard'
import DaemonBrowseCard from '@/components/daemons/DaemonBrowseCard'
import DaemonMonitorCard from '@/components/daemons/DaemonMonitorCard'
import { ExecutionFooter } from '@/components/projects/ExecutionFooter'
import EmptyState from './EmptyState'
import ExecutionStatusBar from './ExecutionStatusBar'

// Full-page screens are loaded when first opened, so the first screen of the app is smaller.
const MemoryBrowseCard = lazy(() => import('@/components/memory/MemoryBrowseCard'))
const RAGBrowseCard = lazy(() => import('@/components/rag/RAGBrowseCard'))
const SkillsMainView = lazy(() => import('@/components/skills/SkillsMainView'))
const AgentsMainView = lazy(() => import('@/components/agents/AgentsMainView'))
const DaemonsMainView = lazy(() => import('@/components/daemons/DaemonsMainView'))
const ProjectsBrowseCard = lazy(() => import('@/components/projects/ProjectsBrowseCard'))
const MCPPanel = lazy(() => import('@/components/panels/MCPPanel'))
const HooksPanel = lazy(() => import('@/components/panels/HooksPanel'))
const DocsPanel = lazy(() => import('@/components/docs/DocsPanel'))
const ScriptsView = lazy(() => import('@/components/daemons/ScriptsView'))
const StorageView = lazy(() => import('@/components/storage/StorageView'))
const FileLibrary = lazy(() => import('@/components/library/FileLibrary'))
const WelcomePanel = lazy(() => import('@/components/welcome/WelcomePanel'))

export default function ChatView() {
  const activeConversationId  = useChatStore(s => s.activeConversationId)
  const activeExecutionId     = useChatStore(s => s.activeExecutionId)
  const messages              = useChatStore(s => s.messages)
  const hasMoreMessages       = useChatStore(s => s.hasMoreMessages)
  const nextMessageCursor     = useChatStore(s => s.nextMessageCursor)
  const prependMessages       = useChatStore(s => s.prependMessages)
  const isStreaming            = useChatStore(s => s.isStreaming)
  const viewMode              = useChatStore(s => s.viewMode)
  const activeViewTarget      = useChatStore(s => s.activeViewTarget)
  const replayLoading         = useChatStore(s => s.replayLoading)
  const setViewWelcome        = useChatStore(s => s.setViewWelcome)
  const messagesLoadError     = useChatStore(s => s.messagesLoadError)
  const loadConversationMessages = useLoadConversationMessages()
  const username              = useAuthStore(s => s.username)

  const scrollRef   = useRef<HTMLDivElement>(null)
  const bottomRef   = useRef<HTMLDivElement>(null)
  const [loadingOlder, setLoadingOlder] = useState(false)
  const [draft, setDraft]     = useState('')
  const [atBottom, setAtBottom] = useState(true)

  const forceWelcome      = useChatStore(s => s.forceWelcome)
  const clearForceWelcome = useChatStore(s => s.clearForceWelcome)

  // Show welcome on first login per user, or whenever app-installed IPC fires
  useEffect(() => {
    if (!username) return
    const key = `eva_welcome_seen_${username}`
    if (forceWelcome || !localStorage.getItem(key)) {
      setViewWelcome()
      localStorage.setItem(key, '1')
      if (forceWelcome) clearForceWelcome()
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [username, forceWelcome])

  // Chat SSE — fires in conversation mode OR when a project conversation is open
  const projectConvId = useChatStore(s => s.projectConvId)
  const sseActive = viewMode === 'conversation' || (viewMode === 'projects' && !!projectConvId)
  useSSE(
    sseActive ? activeConversationId : null,
    sseActive ? activeExecutionId    : null,
  )

  // Track whether user is near the bottom
  const handleScroll = useCallback(() => {
    const el = scrollRef.current
    if (!el) return
    const distFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight
    setAtBottom(distFromBottom < SCROLL_AT_BOTTOM_PX)
  }, [])

  // Auto-scroll only when already at bottom
  useEffect(() => {
    if (atBottom) {
      bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
    }
  }, [messages, atBottom])

  // When a new streaming response starts always scroll to bottom
  useEffect(() => {
    if (isStreaming) {
      setAtBottom(true)
      setTimeout(() => bottomRef.current?.scrollIntoView({ behavior: 'smooth' }), SCROLL_DELAY_MS)
    }
  }, [isStreaming])

  const scrollToBottom = () => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
    setAtBottom(true)
  }

  // B-013: load older (paginated) messages
  const handleLoadOlder = async () => {
    if (!activeConversationId || !nextMessageCursor || loadingOlder) return
    setLoadingOlder(true)
    const prevScrollHeight = scrollRef.current?.scrollHeight ?? 0
    try {
      const { messages: older, has_more, next_cursor } = await conversationsApi.getMessages(
        activeConversationId,
        { limit: 50, before: nextMessageCursor }
      )
      prependMessages(apiMessagesToUI(older), has_more, next_cursor)
      // Maintain scroll position after prepend so content doesn't jump
      requestAnimationFrame(() => {
        if (scrollRef.current) {
          scrollRef.current.scrollTop =
            scrollRef.current.scrollHeight - prevScrollHeight
        }
      })
    } catch (err) {
      if (import.meta.env.DEV) console.error('[ChatView] failed to load older messages', err)
    } finally { setLoadingOlder(false) }
  }

  // Suggestion chip → populate the input and focus it
  const handleSuggestionSelect = (text: string) => {
    setDraft(text)
  }

  // Edit and retry of a user message (shared with the project conversation view)
  const messageActions = useMessageActions({ setDraft })
  const { handleEditSend, handleRetry } = messageActions

  return (
    <div className="flex flex-col h-full relative">
      {/* Changes made to the session for the user (e.g. a reasoning level the model does not offer) */}
      <SessionNotices />

      {/* Hide chat chrome when a full-view panel is active */}
      {!isPanelViewMode(viewMode) && (
        <>
          <ExecutionStatusBar />
        </>
      )}

      {/* Full-view panels — rendered outside scroll container so their headers stay fixed */}
      <Suspense fallback={<div className="u-pempty"><Loader2 size={20} className="u-spin" /></div>}>
      {viewMode === 'memory'    && <MemoryBrowseCard />}
      {viewMode === 'rag'       && <RAGBrowseCard />}
      {viewMode === 'projects'  && <ProjectsBrowseCard />}
      {viewMode === 'skills'    && <SkillsMainView />}
      {viewMode === 'agents'    && <AgentsMainView />}
      {viewMode === 'daemons'   && <DaemonsMainView />}
      {viewMode === 'mcp'       && <MCPPanel />}
      {viewMode === 'hooks'     && <HooksPanel />}
      {viewMode === 'docs'      && <DocsPanel />}
      {viewMode === 'library'   && <FileLibrary />}
      {viewMode === 'scripts'   && <ScriptsView />}
      {viewMode === 'storage'   && <StorageView />}
      {viewMode === 'welcome'   && <WelcomePanel />}
      </Suspense>

      {/* Message area */}
      <div
        ref={scrollRef}
        onScroll={handleScroll}
        className={`flex-1 overflow-y-auto${isPanelViewMode(viewMode) ? ' hidden' : ''}`}
      >
        {/* Load older button */}
        {hasMoreMessages && messages.length > 0 && (
          <div className="flex justify-center pt-4 pb-2 sticky top-0 z-10">
            <button
              onClick={handleLoadOlder}
              disabled={loadingOlder}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-medium transition-all duration-150"
              style={{
                background: 'var(--surface-2)',
                border: '1px solid var(--border)',
                color: 'var(--text-3)',
                backdropFilter: 'blur(8px)',
                boxShadow: 'var(--shadow-pop)',
              }}
            >
              {loadingOlder
                ? <Loader2 size={12} className="u-spin" />
                : <ChevronUp size={12} />}
              {loadingOlder ? 'Loading…' : 'Load older messages'}
            </button>
          </div>
        )}

        <div className="px-4 py-6">
          {/* Daemon/Agent viewport: loading state */}
          {replayLoading && (
            <div className="flex flex-col items-center justify-center py-20 gap-3">
              <Loader2 size={24} className="u-spin" style={{ color: 'var(--accent)' }} />
              <p className="text-xs" style={{ color: 'var(--text-3)' }}>Loading execution…</p>
            </div>
          )}

          {/* Daemon browse: panel opened, no daemon selected yet */}
          {!replayLoading && viewMode === 'daemon' && activeViewTarget === null && (
            <DaemonBrowseCard />
          )}

          {/* Daemon viewport: a daemon is selected. A daemon has no chat: this shows whether a run waits for the user and how the latest run ended. */}
          {viewMode === 'daemon' && activeViewTarget !== null && (
            <DaemonMonitorCard name={activeViewTarget.name} />
          )}

          {/* Agent browse: panel opened, no agent selected yet */}
          {!replayLoading && viewMode === 'agent' && activeViewTarget === null && (
            <AgentBrowseCard />
          )}

          {/* Agent viewport: specific agent selected, no messages yet */}
          {!replayLoading && viewMode === 'agent' && activeViewTarget !== null && messages.length === 0 && (
            <AgentProfileCard target={activeViewTarget} />
          )}

          {/* Section 95 — a real, selected conversation whose messages failed
              to load. Distinct from EmptyState below: activeConversationId
              is set here, so this is "we couldn't load it," not "nothing's
              selected yet" — the exact confusion the original bug report was
              about (a real conversation looked like a fresh, empty chat). */}
          {!replayLoading && viewMode === 'conversation' && messages.length === 0
            && activeConversationId && messagesLoadError && (
            <div className="flex flex-col items-center justify-center gap-3 py-20 text-center px-6">
              <p style={{ color: 'var(--bad)', fontSize: 'var(--fs-sm)' }}>{messagesLoadError}</p>
              <button
                onClick={() => void loadConversationMessages(activeConversationId)}
                className="btn ghost"
                style={{ fontSize: 'var(--fs-xs)' }}
              >
                Retry
              </button>
            </div>
          )}

          {/* Normal conversation: empty state */}
          {!replayLoading && viewMode === 'conversation' && messages.length === 0
            && !(activeConversationId && messagesLoadError) && (
            <EmptyState onSelect={handleSuggestionSelect} />
          )}

          {/* Message list — shown in all modes once messages arrive */}
          {messages.length > 0 && !replayLoading && (
            <MessageList
              messages={messages}
              onEditSend={viewMode === 'conversation' ? handleEditSend : undefined}
              onRetry={viewMode === 'conversation' ? handleRetry : undefined}
              onRewind={viewMode === 'conversation' ? messageActions.openRewind : undefined}
              onFork={viewMode === 'conversation' ? messageActions.fork : undefined}
              onSummarize={viewMode === 'conversation' ? messageActions.summarize : undefined}
            />
          )}

          {/* Execution footer — appears once streaming ends, for any mode with an execution */}
          {!isStreaming && !replayLoading && activeExecutionId && messages.length > 0 && (
            <ExecutionFooter executionId={activeExecutionId} />
          )}
          <div ref={bottomRef} className="h-2" />
        </div>
      </div>

      {/* Scroll-to-bottom FAB */}
      <div
        className="absolute right-5 transition-all duration-300 z-10"
        style={{
          bottom: '100px',
          opacity: !atBottom && messages.length > 0 ? 1 : 0,
          transform: !atBottom && messages.length > 0 ? 'translateY(0)' : 'translateY(8px)',
          pointerEvents: !atBottom && messages.length > 0 ? 'auto' : 'none',
        }}
      >
        <button
          onClick={scrollToBottom}
          className="w-8 h-8 rounded-full flex items-center justify-center transition-all duration-150"
          style={{
            background: 'var(--surface-2)',
            border: '1px solid var(--border)',
            color: 'var(--text-2)',
            boxShadow: 'var(--shadow-pop)',
          }}
        >
          <ChevronDown size={15} />
        </button>
      </div>

      {/* Hide input in browse-idle mode and all non-interactive panel views */}
      {!(
        (activeViewTarget === null && (viewMode === 'daemon' || viewMode === 'agent')) ||
        isPanelViewMode(viewMode)
      ) && (
        <>
          {viewMode === 'conversation' && <MessageActionsLayer actions={messageActions} />}
          <MessageInput value={draft} onChange={setDraft} />
        </>
      )}
    </div>
  )
}

