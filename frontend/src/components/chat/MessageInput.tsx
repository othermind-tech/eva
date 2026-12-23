import { useRef, type KeyboardEvent, type FormEvent, useEffect, useState, useCallback } from 'react'
import { Send, Square, Zap, Brain, Bot, Check, Play, Loader2, Paperclip, FileText, ImageIcon, MessageSquare, X as XIcon } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { chatApi } from '@/api/chat'
import { sessionApi } from '@/api/session'
import { conversationsApi } from '@/api/conversations'
import { daemonsApi } from '@/api/daemons'
import { triggerSentence, useDaemonTrigger } from '@/hooks/useDaemonTrigger'
import RunStrip from '@/components/run/RunStrip'
import { attachmentsApi } from '@/api/attachments'
import { executionsApi } from '@/api/executions'
import { providersApi } from '@/api/tools'
import { useChatStore } from '@/store/chatStore'
import { useSessionStore } from '@/store/sessionStore'
import { useUiStore } from '@/store/uiStore'
import { useSettings } from '@/settings/settingsStore'
import { cn } from '@/lib/utils'
import { extractErrorDetail, friendlyUploadError, isLegacyConversationError, isUnreachableError, parseProviderError, REASON_NOT_CONFIGURED, type ProviderProblem } from '@/lib/errors'
import { MAX_INPUT_ROWS, TEXTAREA_ROW_HEIGHT_PX } from '@/lib/constants'
import type { ConversationAttachmentResponse, ReasoningLevel } from '@/types/api'
import { REASONING_LEVELS } from '@/types/api'
import { Button, Chip, Dialog, IconButton, Menu, MenuItem, MenuLabel, MenuSeparator, Textarea } from '@/ui'
import ModelChip from './ModelChip'
import { ModesButton } from './ModesButton'

interface Props {
  value:    string
  onChange: (v: string) => void
}

export default function MessageInput({ value, onChange }: Props) {
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const queryClient = useQueryClient()

  const isStreaming           = useChatStore(s => s.isStreaming)
  const stopRequested         = useChatStore(s => s.stopRequested)
  const setStopRequested      = useChatStore(s => s.setStopRequested)
  const activeConversationId  = useChatStore(s => s.activeConversationId)
  const addUserMessage        = useChatStore(s => s.addUserMessage)
  const setMessageId          = useChatStore(s => s.setMessageId)
  const truncateMessagesFrom  = useChatStore(s => s.truncateMessagesFrom)
  const addStreamError        = useChatStore(s => s.addStreamError)
  const setWorkerDown         = useChatStore(s => s.setWorkerDown)
  const setActiveConversation = useChatStore(s => s.setActiveConversation)
  const setActiveConvInPlace  = useChatStore(s => s.setActiveConvInPlace)
  const setActiveExecution    = useChatStore(s => s.setActiveExecution)
  const setStreaming           = useChatStore(s => s.setStreaming)
  const viewMode             = useChatStore(s => s.viewMode)
  const activeViewTarget     = useChatStore(s => s.activeViewTarget)
  const setViewDaemon        = useChatStore(s => s.setViewDaemon)
  const setViewConversation  = useChatStore(s => s.setViewConversation)
  const setProjectConvId     = useChatStore(s => s.setProjectConvId)
  const projectBrowseId      = useChatStore(s => s.projectBrowseId)
  const config                = useSessionStore(s => s.config)
  const setConfig             = useSessionStore(s => s.setConfig)
  const markClean             = useSessionStore(s => s.markClean)
  const addNotices            = useSessionStore(s => s.addNotices)
  const activeProjectId       = useSessionStore(s => s.activeProjectId)
  const activeProjectName     = useSessionStore(s => s.activeProjectName)
  const setActiveProject      = useSessionStore(s => s.setActiveProject)
  const openProviderRequired  = useUiStore(s => s.openProviderRequired)
  const openSettings          = useSettings(s => s.openSettings)

  // Daemon trigger state
  const [triggering,    setTriggering]    = useState(false)
  const [triggerError,  setTriggerError]  = useState<string | null>(null)
  const [triggerNote,   setTriggerNote]   = useState<string | null>(null)
  const daemonTrigger = useDaemonTrigger()
  const [projectError,  setProjectError]  = useState<string | null>(null)
  // Section 102 - POST /chat refused a stale provider/model (key removed, model no
  // longer usable). The message was NOT queued, so the bubble is rolled back and the
  // draft restored; this banner says why, with a shortcut to the fix.
  const [providerProblem, setProviderProblem] = useState<ProviderProblem | null>(null)
  const pendingUserMsgRef = useRef<string | null>(null)

  // System prompt quick-set
  const [promptOpen, setPromptOpen]     = useState(false)
  const [promptText, setPromptText]     = useState('')

  // Attachment state
  const attachFileRef                             = useRef<HTMLInputElement>(null)
  const attachImageRef                            = useRef<HTMLInputElement>(null)
  const [attachUploading, setAttachUploading]     = useState(false)
  const [attachError,    setAttachError]          = useState<string | null>(null)
  const [pickingRefType, setPickingRefType]       = useState<'conversation' | 'execution' | null>(null)

  // Per-model capabilities — needed for vision gate
  const { data: modelCaps } = useQuery({
    queryKey: ['capabilities', config.provider, config.model],
    queryFn:  () => providersApi.getCapabilities(config.provider!, config.model!),
    enabled:  !!(config.provider && config.model),
    staleTime: 5 * 60_000,
  })
  const supportsVision = modelCaps?.supports_vision ?? false

  // Linked attachments for the active conversation
  const { data: linkedAttachments = [], refetch: refetchAttachments } = useQuery<ConversationAttachmentResponse[]>({
    queryKey: ['conversation-attachments', activeConversationId],
    queryFn:  () => attachmentsApi.getConversationAttachments(activeConversationId!),
    enabled:  !!activeConversationId,
  })

  // the link carries only the file's id: its name is in the library
  const { data: library = [] } = useQuery({
    queryKey: ['attachments'],
    queryFn:  () => attachmentsApi.list(),
    enabled:  linkedAttachments.some(a => !!a.attachment_id),
    staleTime: 30_000,
  })
  const fileName = (id?: string | null) => library.find(f => f.attachment_id === id)?.filename

  // Executions for ref picker
  const { data: executions = [] } = useQuery({
    queryKey: ['executions-pick'],
    queryFn:  () => executionsApi.list({ limit: 30 }),
    enabled:  pickingRefType === 'execution',
    staleTime: 30_000,
  })

  // Conversations for ref picker — live query, enabled only when picker is open
  // Falls back to whatever is already in cache so the list appears instantly
  const { data: pickerConversations = [] } = useQuery({
    queryKey:  ['conversations'],
    queryFn:   conversationsApi.list,
    enabled:   pickingRefType === 'conversation',
    staleTime: 30_000,
  })

  // Upload a file/image to library then link to conversation
  const handleAttachFile = async (file: File, type: 'file' | 'image') => {
    if (type === 'image' && !supportsVision) {
      setAttachError('Current model does not support vision/images')
      setTimeout(() => setAttachError(null), 4000)
      return
    }
    setAttachUploading(true)
    setAttachError(null)
    try {
      const att = await attachmentsApi.upload(file, activeProjectId ?? undefined)
      if (activeConversationId) {
        await attachmentsApi.linkToConversation(activeConversationId, { attachment_id: att.attachment_id })
        refetchAttachments()
      }
    } catch (err: unknown) {
      // client.ts flattens every error to { status, detail } - there is no `.response`, so
      // reading e.response.status here meant the 422/409 messages never showed.
      const status = (err as { status?: number } | null)?.status
      if (status === 422) {
        setAttachError(friendlyUploadError(extractErrorDetail(err, 'File type not supported by this model')))
      } else if (status === 409) {
        setAttachError('Already attached')
      } else if (status === 507) {
        // H-01: the disk is nearly full. The message says how much is free and what EVA keeps free: shown as it is
        setAttachError(extractErrorDetail(err, 'Not enough free disk space to add this file.'))
      } else {
        setAttachError('Upload failed — try again')
      }
      setTimeout(() => setAttachError(null), status === 507 ? 9000 : 4000)
    } finally {
      setAttachUploading(false)
    }
  }

  // Link a conversation reference
  const handleAttachConvRef = async (refConvId: string) => {
    if (!activeConversationId) return
    try {
      await attachmentsApi.linkToConversation(activeConversationId, { conversation_ref_id: refConvId })
      refetchAttachments()
    } catch {
      setAttachError('Failed to link conversation')
      setTimeout(() => setAttachError(null), 3000)
    } finally {
      setPickingRefType(null)
    }
  }

  // Link an execution reference
  const handleAttachExecRef = async (refExecId: string) => {
    if (!activeConversationId) return
    try {
      await attachmentsApi.linkToConversation(activeConversationId, { execution_ref_id: refExecId })
      refetchAttachments()
    } catch {
      setAttachError('Failed to link execution')
      setTimeout(() => setAttachError(null), 3000)
    } finally {
      setPickingRefType(null)
    }
  }

  // Unlink an attachment from the conversation
  const handleUnlink = async (caId: string) => {
    if (!activeConversationId) return
    try {
      await attachmentsApi.unlinkFromConversation(activeConversationId, caId)
      refetchAttachments()
    } catch { /* silent */ }
  }

  // Helper: look up current conversation's system_prompt from cache
  const getActiveSystemPrompt = useCallback((): string => {
    const convs = queryClient.getQueryData<{ id: string; system_prompt?: string | null }[]>(['conversations'])
    const conv  = convs?.find(c => c.id === activeConversationId)
    return conv?.system_prompt ?? ''
  }, [queryClient, activeConversationId])

  // When conversation changes: sync promptText; open panel for new chats, close for existing
  useEffect(() => {
    if (activeConversationId) {
      setPromptOpen(false)
      setPromptText(getActiveSystemPrompt())
    } else {
      // New conversation: the instructions box stays closed (the "Instructions" chip opens it) so a new chat starts with just the message box
      setPromptOpen(false)
      setPromptText('')
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeConversationId])

  // Reasoning — same rules as ReasoningControl in settings panels
  const capsSupportsReasoning = modelCaps?.supports_reasoning           // undefined=loading | true | false
  const capsCanDisable        = modelCaps?.reasoning_can_disable        // undefined=loading | true | false | null
  const pickerLevels: ReasoningLevel[] = (modelCaps?.reasoning_levels?.length
    ? modelCaps.reasoning_levels as ReasoningLevel[]
    : REASONING_LEVELS)
  const showOff              = capsCanDisable !== false                 // hide Off when model can't disable
  const reasoningLevel       = config.reasoning ?? null
  const effectiveReasoningOn = capsCanDisable === false ? true : reasoningLevel != null

  const [togglingR,   setTogglingR]   = useState(false)
  const handleReasoningSelect = async (level: ReasoningLevel | null) => {
    if (togglingR) return
    const prev = config.reasoning
    setConfig({ reasoning: level })
    setTogglingR(true)
    try {
      const data = await sessionApi.setSession({ ...config, reasoning: level })
      // Sync back if backend snapped the level (e.g. model doesn't support the requested level)
      if (data.reasoning !== level) setConfig({ reasoning: data.reasoning ?? null })
      if (data.warnings?.length) addNotices(data.warnings)
      markClean()
    } catch {
      setConfig({ reasoning: prev })
    } finally {
      setTogglingR(false)
    }
  }

  // When value is set externally (suggestion chip click), focus + resize the textarea
  useEffect(() => {
    if (value && textareaRef.current) {
      textareaRef.current.focus()
      textareaRef.current.style.height = 'auto'
      textareaRef.current.style.height =
        Math.min(textareaRef.current.scrollHeight, TEXTAREA_ROW_HEIGHT_PX * MAX_INPUT_ROWS) + 'px'
    }
  }, [value])

  const { mutate: send } = useMutation({
    // Accept message as parameter — do NOT close over `value` (it may have been
    // cleared by onChange('') before mutationFn executes)
    mutationFn: (msgText: string) => chatApi.send({
      message:         msgText,
      conversation_id: activeConversationId ?? undefined,
      // In project browse mode, link to the browsed project (not the session-level project)
      project_id:      viewMode === 'projects'
                         ? (projectBrowseId ?? undefined)
                         : (activeProjectId ?? undefined),
    }),
    onSuccess: (data) => {
      if (import.meta.env.DEV) console.debug('[chat] POST /chat response →', data)
      // The message was added locally under a local id. Give it the backend's, so a later edit or retry cuts the right turn.
      if (data.user_message_id && pendingUserMsgRef.current) setMessageId(pendingUserMsgRef.current, data.user_message_id)
      pendingUserMsgRef.current = null
      if (viewMode === 'projects') {
        // Stay in project mode — update IDs without switching viewMode to 'conversation'
        setActiveConvInPlace(data.conversation_id)
        setActiveExecution(data.execution_id)
        // A conversation that already exists keeps its title; only a new one has none yet.
        setProjectConvId(data.conversation_id, data.conversation_id === activeConversationId ? useChatStore.getState().projectConvTitle : null)
      } else {
        setActiveConversation(data.conversation_id)
        setActiveExecution(data.execution_id)
      }
      setStreaming(true)
      queryClient.invalidateQueries({ queryKey: ['conversations'] })
      // Save system prompt if set — works for both new convs and existing ones
      if (promptText.trim()) {
        conversationsApi.setSystemPrompt(data.conversation_id, promptText.trim())
          .then(() => {
            setPromptText('')
            setPromptOpen(false)
          })
          .catch(() => { /* non-critical — silent fail */ })
      }
    },
    onError: (err, msgText) => {
      if (import.meta.env.DEV) console.error('[chat] POST /chat failed →', err)
      const problem = parseProviderError(err)
      if (problem) {
        if (pendingUserMsgRef.current) truncateMessagesFrom(pendingUserMsgRef.current)
        pendingUserMsgRef.current = null
        onChange(msgText)
        setProviderProblem(problem)
        return
      }
      const apiErr = err as { status?: number; detail?: string | { error_code?: string } }
      if (apiErr.status === 403) {
        setProjectError('Project is paused or archived — new conversations can\'t be linked. Resume the project or clear it.')
        setActiveProject(null, null)
        return
      }
      // Reactive fallback for the proactive check in handleSubmit below — covers
      // the race where a provider was configured at page-load but removed/
      // invalidated server-side (e.g. another tab) between then and send-time.
      if (apiErr.status === 424 && typeof apiErr.detail === 'object' && apiErr.detail?.error_code === 'provider_not_configured') {
        openProviderRequired()
        return
      }
      // Section 95 — everything else previously did nothing at all: the
      // user's message was already shown (optimistic addUserMessage above),
      // then the turn just silently went nowhere. Reuses the existing
      // ErrorBlock + Retry affordance (ChatView.tsx's handleRetry already
      // walks back to the preceding user message and resends it) rather than
      // a new "failed" flag on the bubble itself — same visible result
      // (an error right under the message that failed, with a working
      // retry), no new UI. Unreachable also raises the shared WorkerDownBanner;
      // a real error response (400/422/500/...) doesn't — the server clearly
      // is running, so "check that the backend service is running" would be wrong.
      if (isUnreachableError(err)) {
        setWorkerDown(true)
        addStreamError("Could not reach the server. Check your connection and try again.", 'network')
      } else if (isLegacyConversationError(err)) {
        // TR-07: an old conversation can be read but not continued. A retry can never succeed.
        addStreamError(extractErrorDetail(err, 'This conversation can be read but not continued.'), 'legacy_conversation')
      } else {
        addStreamError(extractErrorDetail(err, 'Something went wrong sending this message.'), 'send_failed')
      }
    },
  })

  // /cancel is fire-and-forget on the backend (sets a flag the worker checks on its
  // next cycle) — it does NOT mean the run has actually stopped. Flipping isStreaming
  // here would be a lie: the assistant message, token counts, and duration all keep
  // updating for however long the in-flight tool call actually takes to unwind. Show
  // "Stopping…" instead and let the real terminal SSE event (done/cancelled, handled
  // in useSSE.ts via setStreaming) end the stream.
  const { mutate: cancel } = useMutation({
    mutationFn: () => chatApi.cancel(activeConversationId!),
    onSuccess: () => setStopRequested(true),
    onError:   () => setStopRequested(false),
  })

  // ── Daemon trigger ────────────────────────────────────────────────────────
  const handleDaemonTrigger = async (e?: FormEvent) => {
    e?.preventDefault()
    if (!activeViewTarget || triggering || isStreaming) return
    // a script daemon needs no provider (and the monitor's script flag is read from the daemon itself)
    let script = viewedDaemon?.execution_mode === 'script'
    if (!viewedDaemon) { try { script = (await daemonsApi.getOne(activeViewTarget.name)).execution_mode === 'script' } catch { /* the trigger call reports a real problem */ } }
    if (!script && !config.provider) { openProviderRequired(); return }
    const contextMsg = script ? undefined : (value.trim() || undefined)
    setTriggering(true)
    setTriggerError(null)
    setTriggerNote(null)
    try {
      const outcome = await daemonTrigger.trigger(activeViewTarget.name, contextMsg)
      if (outcome.kind === 'declined') return          // what was typed stays
      if (outcome.kind === 'already-waiting') { setTriggerNote(triggerSentence(outcome)); setTimeout(() => setTriggerNote(null), 5000); return }
      onChange('')
      const note = outcome.kind === 'queued' ? triggerSentence(outcome) : contextMsg && outcome.contextUsed ? 'Your context was added to this run.' : null
      if (note) { setTriggerNote(note); setTimeout(() => setTriggerNote(null), 5000) }
      if (textareaRef.current) textareaRef.current.style.height = 'auto'
      // Switch to this daemon's monitor (its card shows the new run as soon as the backend lists it). A run that waits has
      // nothing to show yet.
      if (outcome.kind === 'started') setViewDaemon(activeViewTarget.name, outcome.executionId)
    } catch (err) {
      setTriggerError(extractErrorDetail(err, 'Trigger failed — check daemon is enabled'))
      setTimeout(() => setTriggerError(null), 4000)
    } finally {
      setTriggering(false)
    }
  }

  // ── Conversation submit ───────────────────────────────────────────────────
  const handleSubmit = (e?: FormEvent) => {
    e?.preventDefault()
    // In agent mode: switch to conversation first, pre-fill system prompt from agent
    if (viewMode === 'agent') {
      const agentPrompt = activeViewTarget?.systemPrompt
      if (agentPrompt && !promptText) setPromptText(agentPrompt)
      setViewConversation()
      // Fall through — the send below will create a new conversation
    }
    const trimmed = value.trim()
    if (!trimmed || isStreaming) return
    if (!config.provider) { openProviderRequired(); return }
    setProviderProblem(null)
    pendingUserMsgRef.current = addUserMessage(trimmed)
    onChange('')
    if (textareaRef.current) textareaRef.current.style.height = 'auto'
    send(trimmed)
  }

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSubmit()
    }
  }

  const handleInput = () => {
    const ta = textareaRef.current
    if (!ta) return
    ta.style.height = 'auto'
    ta.style.height = Math.min(ta.scrollHeight, TEXTAREA_ROW_HEIGHT_PX * MAX_INPUT_ROWS) + 'px'
    onChange(ta.value)
  }

  const isDaemonMode = viewMode === 'daemon'
  // P-05a: a script daemon makes no model call: no context can be added to its run, and no chat model is needed to trigger it
  const { data: viewedDaemon } = useQuery({ queryKey: ['daemon', activeViewTarget?.name], queryFn: () => daemonsApi.getOne(activeViewTarget!.name), enabled: isDaemonMode && !!activeViewTarget?.name, staleTime: 30_000 })
  const isScriptDaemon = isDaemonMode && viewedDaemon?.execution_mode === 'script'
  const isAgentMode  = viewMode === 'agent'

  const canSend  = value.trim().length > 0 && !isStreaming
  // Daemon trigger can fire even with empty context (optional)
  const canTrigger = !triggering && !isStreaming
  const tokenEst = value.length > 24 ? Math.ceil(value.length / 4) : null

  const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

  return (
    <div className="u-composer-wrap">
      {!isDaemonMode && <RunStrip />}
      <form onSubmit={isDaemonMode ? handleDaemonTrigger : handleSubmit} className={cn('u-composer', isStreaming && 'u-streaming')}>
        {isStreaming && <div className="u-stream-bar" aria-hidden><div className="streaming-progress-bar" /></div>}

        {/* Attachments linked to this conversation */}
        {!isDaemonMode && linkedAttachments.length > 0 && (
          <div className="u-attach-row">
            {linkedAttachments.map(ca => {
              const icon =
                ca.attachment_type === 'image' ? <ImageIcon size={12} />
                : ca.attachment_type === 'conversation_ref' ? <MessageSquare size={12} />
                : ca.attachment_type === 'execution_ref' ? <Zap size={12} />
                : <FileText size={12} />
              const label =
                ca.attachment_type === 'conversation_ref' ? `conv: ${ca.ref_conversation_id?.slice(0, 8)}`
                : ca.attachment_type === 'execution_ref' ? `exec: ${ca.ref_execution_id?.slice(0, 8)}`
                : fileName(ca.attachment_id) ?? (ca.attachment_type === 'image' ? 'image' : 'file')
              return (
                <span key={ca.conversation_attachment_id} className="u-badge u-accent u-attach">
                  {icon}<span className="u-mono u-attach-name" title={label}>{label}</span>
                  <button type="button" onClick={() => handleUnlink(ca.conversation_attachment_id)} aria-label="Remove attachment" title="Remove attachment"><XIcon size={12} /></button>
                </span>
              )
            })}
          </div>
        )}

        <textarea
          ref={textareaRef}
          value={value}
          onInput={handleInput}
          onChange={e => onChange(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder={
            isStreaming ? 'EVA is responding…'
            : isScriptDaemon ? 'This daemon runs a saved script, so there is no context to add.'
            : isDaemonMode ? 'Add context for this trigger… (optional, ↵ to trigger)'
            : isAgentMode ? `Chat using ${activeViewTarget?.name ?? 'this agent'}'s config… (↵ send)`
            : 'Ask EVA anything…  (↵ send · Shift+↵ newline)'
          }
          rows={1}
          disabled={isStreaming || isScriptDaemon}
          aria-label="Message"
          style={{ maxHeight: `${TEXTAREA_ROW_HEIGHT_PX * MAX_INPUT_ROWS}px` }}
        />

        {isDaemonMode && triggerError && <div className="u-inline-note u-bad" role="alert">{triggerError}</div>}
        {isDaemonMode && triggerNote && !triggerError && <div className="u-inline-note" role="status">{triggerNote}</div>}

        {/* Section 102 - stale provider/model rejected by POST /chat */}
        {providerProblem && (
          <div className="u-inline-note u-warn" role="alert">
            <span className="u-grow">{providerProblem.message} Your message was not sent.</span>
            <Button size="sm" onClick={() => openSettings(providerProblem.reason === REASON_NOT_CONFIGURED ? 'keys' : 'models', { keyProvider: config.provider ?? null })}>
              {providerProblem.reason === REASON_NOT_CONFIGURED ? 'Open API Keys' : 'Choose provider'}
            </Button>
            <IconButton label="Dismiss" onClick={() => setProviderProblem(null)}><XIcon size={14} /></IconButton>
          </div>
        )}
        {projectError && (
          <div className="u-inline-note u-warn" role="alert">
            <span className="u-grow">{projectError}</span>
            <IconButton label="Dismiss" onClick={() => setProjectError(null)}><XIcon size={14} /></IconButton>
          </div>
        )}
        {attachError && <div className="u-inline-note u-bad" role="alert">{attachError}</div>}

        {/* Instructions for this chat (the system prompt), quick-set */}
        {!isDaemonMode && promptOpen && (
          <div className="u-prompt-box">
            <div className="u-row"><Bot size={14} aria-hidden /><b>System Prompt</b><span className="u-grow" /><span className="u-faint" style={{ fontSize: 'var(--fs-xs)' }}>{promptText.length}/2000</span></div>
            <Textarea rows={3} value={promptText} aria-label="System prompt" onChange={e => setPromptText(e.target.value.slice(0, 2000))}
              placeholder="Set instructions or a persona for this conversation… (optional)" style={{ marginTop: 6 }} />
          </div>
        )}

        <div className="u-comp-row">
          {!isDaemonMode && (
            <>
              <Menu side="top" align="start" width={270} trigger={
                <IconButton label="Attach file, image, or reference" pressed={linkedAttachments.length > 0 || attachUploading}>
                  {attachUploading ? <Loader2 size={16} className="u-spin" /> : <Paperclip size={16} />}
                </IconButton>
              }>
                <MenuLabel>Attach context</MenuLabel>
                <MenuItem icon={<FileText size={15} />} onSelect={() => attachFileRef.current?.click()}>Upload File<span className="u-faint"> · PDF, DOCX, TXT, MD</span></MenuItem>
                <MenuItem icon={<ImageIcon size={15} />} onSelect={() => {
                  if (!supportsVision) { setAttachError('Current model does not support images'); setTimeout(() => setAttachError(null), 3000) }
                  else attachImageRef.current?.click()
                }}>Upload Image<span className="u-faint"> · {supportsVision ? 'PNG, JPG, WebP, GIF' : 'Not supported by current model'}</span></MenuItem>
                {activeConversationId && (
                  <>
                    <MenuSeparator />
                    <MenuItem icon={<MessageSquare size={15} />} onSelect={() => setPickingRefType('conversation')}>Reference Conversation<span className="u-faint"> · Inject past chat as context</span></MenuItem>
                    <MenuItem icon={<Zap size={15} />} onSelect={() => setPickingRefType('execution')}>Reference Execution<span className="u-faint"> · Inject run history as context</span></MenuItem>
                  </>
                )}
              </Menu>
              <input ref={attachFileRef} type="file" className="u-hidden" accept=".pdf,.docx,.txt,.md,.csv,.json,.xml,.yaml,.yml" aria-label="Upload file"
                onChange={e => { const f = e.target.files?.[0]; if (f) handleAttachFile(f, 'file'); e.target.value = '' }} />
              <input ref={attachImageRef} type="file" className="u-hidden" accept="image/png,image/jpeg,image/webp,image/gif" aria-label="Upload image"
                onChange={e => { const f = e.target.files?.[0]; if (f) handleAttachFile(f, 'image'); e.target.value = '' }} />

              <Chip accent={promptOpen} expanded={promptOpen} title={promptOpen ? 'Hide system prompt' : 'Set system prompt for this conversation'}
                onClick={() => {
                  const next = !promptOpen
                  if (next && !promptText) { const stored = getActiveSystemPrompt(); if (stored) setPromptText(stored) }
                  setPromptOpen(next)
                }}><Bot size={13} aria-hidden /> Instructions</Chip>

              <ModelChip disabled={isStreaming} />

              {capsSupportsReasoning !== false && (
                <Menu side="top" align="start" width={200} trigger={
                  <Chip disabled={togglingR || isStreaming} accent={effectiveReasoningOn} title={effectiveReasoningOn ? 'Reasoning active — click to change level' : 'Reasoning off — click to enable'}>
                    <Brain size={13} className={togglingR ? 'u-pulse' : ''} aria-hidden /> {reasoningLevel ? cap(reasoningLevel) : 'Reasoning'}
                  </Chip>
                }>
                  {/* Off is offered only when the model allows disabling reasoning */}
                  {showOff && <MenuItem onSelect={() => handleReasoningSelect(null)} trailing={reasoningLevel === null ? <Check size={14} /> : undefined}>Off</MenuItem>}
                  {pickerLevels.map(lvl => <MenuItem key={lvl} onSelect={() => handleReasoningSelect(lvl)} trailing={reasoningLevel === lvl ? <Check size={14} /> : undefined}>{cap(lvl)}</MenuItem>)}
                </Menu>
              )}

              {viewMode === 'conversation' && (
                <ModesButton agentMode={config.agent_mode ?? 'auto'} toolApproval={config.tool_approval_mode ?? 'auto'} skillMode={config.skills_mode ?? 'auto'} onChange={setConfig} />
              )}
            </>
          )}
          {activeProjectName && <span className="u-badge u-mono u-trunc" style={{ maxWidth: 140 }} title={`Project: ${activeProjectName}`}>{activeProjectName}</span>}
          {tokenEst && <span className="u-faint" style={{ fontSize: 'var(--fs-xs)', fontVariantNumeric: 'tabular-nums' }}>~{tokenEst.toLocaleString()} tokens</span>}
          <span className="u-spacer" />
          {isStreaming ? (
            <Button variant="danger" onClick={() => !stopRequested && cancel()} disabled={stopRequested}
              title={stopRequested ? 'Waiting for the backend to confirm the run has stopped' : 'Stop generating'}>
              {stopRequested ? <Loader2 size={14} className="u-spin" /> : <Square size={13} fill="currentColor" />} {stopRequested ? 'Stopping…' : 'Stop'}
            </Button>
          ) : isDaemonMode ? (
            <Button type="submit" variant="primary" disabled={!canTrigger} title={`Trigger ${activeViewTarget?.name ?? 'daemon'}`}>
              {triggering ? <Loader2 size={14} className="u-spin" /> : <Play size={13} fill="currentColor" />} {triggering ? 'Triggering…' : 'Trigger'}
            </Button>
          ) : (
            <button type="submit" className="u-send" disabled={!canSend} aria-label="Send message" title="Send message"><Send size={16} strokeWidth={2.4} /></button>
          )}
        </div>
      </form>
      <p className="u-fineprint">LLMs may make mistakes. Always verify critical information</p>

      {/* Pick a conversation or a past run to reference */}
      {daemonTrigger.dialog}
      <Dialog open={pickingRefType !== null} onOpenChange={o => { if (!o) setPickingRefType(null) }}
        title={pickingRefType === 'execution' ? 'Reference Execution' : 'Reference Conversation'}
        description={pickingRefType === 'execution' ? 'Inject run history as context' : 'Inject past chat as context'}
        footer={<><span className="u-grow" /><Button onClick={() => setPickingRefType(null)}>Cancel</Button></>}>
        {pickingRefType === 'conversation' && (
          pickerConversations.filter(c => c.id !== activeConversationId).length === 0
            ? <p className="u-faint">No conversations found</p>
            : pickerConversations.filter(c => c.id !== activeConversationId).map(c => (
              <button key={c.id} type="button" className="u-pick" onClick={() => handleAttachConvRef(c.id)}><MessageSquare size={14} aria-hidden /><span className="u-trunc">{c.title ?? c.id}</span></button>
            ))
        )}
        {pickingRefType === 'execution' && (
          executions.length === 0
            ? <p className="u-faint">No executions found</p>
            : executions.map(ex => (
              <button key={ex.execution_id} type="button" className="u-pick" onClick={() => handleAttachExecRef(ex.execution_id)}>
                <Zap size={14} aria-hidden /><span className="u-mono u-trunc">{ex.execution_id}</span><span className="u-faint" style={{ marginLeft: 'auto' }}>{ex.status}</span>
              </button>
            ))
        )}
      </Dialog>
    </div>
  )
}
