// Edit and retry of a user message, shared by the chat view and the project conversation view.
//
// Both cut the transcript at the user message (UI and server), then send it again. The only difference between
// the two views is how they stay "in" their conversation: a project conversation must not switch the view back
// to plain chat, so it sets the active conversation in place and reloads without leaving the project.
import { useCallback, useState } from 'react'
import type { Dispatch, SetStateAction } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { chatApi } from '@/api/chat'
import { conversationsApi } from '@/api/conversations'
import { useChatStore, apiMessagesToUI } from '@/store/chatStore'
import { useSessionStore } from '@/store/sessionStore'
import { extractErrorDetail, isLegacyConversationError, isUnreachableError } from '@/lib/errors'
import { useLoadConversationMessages } from '@/hooks/useLoadConversationMessages'
import { attachIfRunning } from '@/hooks/attachRunning'
import { forkNotes, rewindErrorText, rewindProblems, rewindResultLine } from '@/lib/rewind'
import type { RewindResult } from '@/types/api'

// A line under the conversation that says what a rewind, an undo, a fork or a summary just did (or why it failed).
export interface ActionNote { id: number; tone: 'info' | 'warn' | 'error'; text: string; lines?: string[] }

// What the Undo bar says about the rewind just done in this view (a reload only knows that one can be undone).
export interface LastRewind { conversationId: string | null; line: string; putBackText: string | null }

let noteSeq = 0

// `setDraft`: the message box of the view this runs in. A rewind puts the message it went back to into it.
export function useMessageActions({ setDraft }: { setDraft?: Dispatch<SetStateAction<string>> } = {}) {
  const activeConversationId = useChatStore(s => s.activeConversationId)
  const messages             = useChatStore(s => s.messages)
  const isStreaming          = useChatStore(s => s.isStreaming)
  const inProject            = useChatStore(s => s.viewMode === 'projects')
  const addUserMessage       = useChatStore(s => s.addUserMessage)
  const setMessageId         = useChatStore(s => s.setMessageId)
  const setActiveConversation = useChatStore(s => s.setActiveConversation)
  const setActiveConvInPlace = useChatStore(s => s.setActiveConvInPlace)
  const setActiveExecution   = useChatStore(s => s.setActiveExecution)
  const setStreaming         = useChatStore(s => s.setStreaming)
  const truncateMessagesFrom = useChatStore(s => s.truncateMessagesFrom)
  const clearMessages        = useChatStore(s => s.clearMessages)
  const loadMessages         = useChatStore(s => s.loadMessages)
  const addStreamError       = useChatStore(s => s.addStreamError)
  const setWorkerDown        = useChatStore(s => s.setWorkerDown)
  const setMessagesLoadError = useChatStore(s => s.setMessagesLoadError)
  const activeProjectId      = useSessionStore(s => s.activeProjectId)
  const loadConversationMessages = useLoadConversationMessages()
  const queryClient          = useQueryClient()

  // Send the text again as a new message of the conversation.
  const resend = useCallback(async (text: string, conversationId: string | null) => {
    const localId = addUserMessage(text)
    try {
      const data = await chatApi.send({
        message:         text,
        conversation_id: conversationId ?? undefined,
        project_id:      activeProjectId ?? undefined,
      })
      // Give the message the backend's id, so a later edit or retry cuts the right turn.
      if (data.user_message_id) setMessageId(localId, data.user_message_id)
      if (inProject) setActiveConvInPlace(data.conversation_id)
      else           setActiveConversation(data.conversation_id)
      setActiveExecution(data.execution_id)
      setStreaming(true)
      queryClient.invalidateQueries({ queryKey: ['conversations'] })
    } catch (err) {
      if (import.meta.env.DEV) console.error('[useMessageActions] resend failed', err)
      // Same as MessageInput.tsx's send: say what went wrong, under the message that failed.
      if (isUnreachableError(err)) {
        setWorkerDown(true)
        addStreamError("Could not reach the server. Check your connection and try again.", 'network')
      } else if (isLegacyConversationError(err)) {
        addStreamError(extractErrorDetail(err, 'This conversation can be read but not continued.'), 'legacy_conversation')
      } else {
        addStreamError(extractErrorDetail(err, 'Something went wrong sending this message.'), 'send_failed')
      }
    }
  }, [addUserMessage, setMessageId, inProject, setActiveConvInPlace, setActiveConversation, setActiveExecution,
      setStreaming, addStreamError, setWorkerDown, activeProjectId, queryClient])

  // Reload the active conversation from the server without leaving the view it is shown in.
  const reload = useCallback(async (conversationId: string) => {
    if (!inProject) { await loadConversationMessages(conversationId); return }
    clearMessages()
    setActiveConvInPlace(conversationId)
    try {
      const { messages: msgs } = await conversationsApi.getMessages(conversationId, { limit: 100 })
      loadMessages(apiMessagesToUI(msgs))
      await attachIfRunning(conversationId)
    } catch (err) {
      if (isUnreachableError(err)) {
        setWorkerDown(true)
        setMessagesLoadError("Couldn't reach the server. Check your connection and try again.")
      } else {
        setMessagesLoadError(extractErrorDetail(err, "Couldn't load this conversation."))
      }
    }
  }, [inProject, loadConversationMessages, clearMessages, setActiveConvInPlace, loadMessages, setWorkerDown, setMessagesLoadError])

  // Cut the transcript at a user message before it is sent again. A cut that deletes nothing means the server
  // did not know that id: usually a message the server never recorded (its send failed), which is fine to send
  // again. To be sure the screen shows the server's transcript and not a guess, reload it then.
  // `undoChanges` (TR-08): also put back the files and other changes EVA made in the removed turns. Off by default;
  // it is only offered when the turns made changes that can be put back.
  const cutAt = useCallback(async (msgId: string, undoChanges = false) => {
    if (!activeConversationId) return
    let deleted = 0
    try { deleted = (await conversationsApi.truncateFrom(activeConversationId, msgId, undoChanges)).deleted } catch { /* reload below */ }
    if (deleted === 0) await reload(activeConversationId)
  }, [activeConversationId, reload])

  // Edit a user message: cut from that message onwards (UI and server), send the new text.
  const handleEditSend = useCallback(async (msgId: string, newText: string, undoChanges = false) => {
    if (isStreaming) return
    truncateMessagesFrom(msgId)
    await cutAt(msgId, undoChanges)
    resend(newText, activeConversationId)
  }, [isStreaming, truncateMessagesFrom, cutAt, resend, activeConversationId])

  // Retry after an error: find the last user message before the error, cut from it, send it again.
  const handleRetry = useCallback(async (errorMsgId: string, undoChanges = false) => {
    if (isStreaming) return
    const idx = messages.findIndex(m => m.id === errorMsgId)
    if (idx <= 0) return
    let userIdx = idx - 1
    while (userIdx >= 0 && messages[userIdx].role !== 'user') userIdx--
    if (userIdx < 0) return
    const userMsg = messages[userIdx]
    const userText = userMsg.blocks
      .filter(b => b.kind === 'text')
      .map(b => b.content)
      .join('\n')
    if (!userText) return
    truncateMessagesFrom(userMsg.id)
    await cutAt(userMsg.id, undoChanges)
    resend(userText, activeConversationId)
  }, [isStreaming, messages, truncateMessagesFrom, cutAt, resend, activeConversationId])

  // ── Rewind, undo, fork, Summarize from here (TR-08) ─────────────────────────────────────────────────────────
  const [rewindFor, setRewindFor]   = useState<string | null>(null)        // message id whose dialog is open
  const [busy, setBusy]             = useState<'undo' | 'fork' | 'summarize' | null>(null)
  const [notes, setNotes]           = useState<ActionNote[]>([])
  const [lastRewind, setLastRewind] = useState<LastRewind | null>(null)

  const addNote = useCallback((tone: ActionNote['tone'], text: string, lines?: string[]) => {
    setNotes(n => [...n, { id: ++noteSeq, tone, text, lines: lines?.length ? lines : undefined }])
  }, [])
  const dismissNote = useCallback((id: number) => setNotes(n => n.filter(x => x.id !== id)), [])

  const openRewind  = useCallback((msgId: string) => { if (!isStreaming) setRewindFor(msgId) }, [isStreaming])
  const closeRewind = useCallback(() => setRewindFor(null), [])

  // The dialog's Rewind succeeded: show the server's transcript, put the message back in the box, offer Undo.
  const finishRewind = useCallback(async (res: RewindResult, putBackText: string | null, yourMessages?: number) => {
    setRewindFor(null)
    setNotes([])
    if (activeConversationId) {
      await reload(activeConversationId)
      queryClient.invalidateQueries({ queryKey: ['rewind-state', activeConversationId] })
      queryClient.invalidateQueries({ queryKey: ['task-suggestions'] })     // cards offered in the removed turns were withdrawn
    }
    queryClient.invalidateQueries({ queryKey: ['conversations'] })
    if (putBackText) setDraft?.(putBackText)
    setLastRewind({ conversationId: activeConversationId, line: rewindResultLine(res, yourMessages), putBackText })
    const problems = rewindProblems(res)
    if (problems.length) addNote('warn', 'Some changes could not be put back:', problems)
  }, [activeConversationId, reload, queryClient, setDraft, addNote])

  const undoRewind = useCallback(async () => {
    if (!activeConversationId || busy) return
    setBusy('undo')
    try {
      const res = await conversationsApi.undoRewind(activeConversationId)
      await reload(activeConversationId)
      queryClient.invalidateQueries({ queryKey: ['task-suggestions'] })     // and the ones it withdrew are open again
      // The message went back into the box with the rewind; it is in the conversation again now.
      if (lastRewind?.putBackText) { const t = lastRewind.putBackText; setDraft?.(d => (d === t ? '' : d)) }
      setLastRewind(null)
      setNotes([])
      const problems = rewindProblems(res)
      addNote(problems.length ? 'warn' : 'info', problems.length ? 'Rewind undone, but some changes could not be put back:' : 'Rewind undone.', problems)
    } catch (err) {
      addNote('error', rewindErrorText(err, 'Could not undo the rewind.'))
    } finally {
      setBusy(null)
      queryClient.invalidateQueries({ queryKey: ['rewind-state', activeConversationId] })
      queryClient.invalidateQueries({ queryKey: ['conversations'] })
    }
  }, [activeConversationId, busy, reload, lastRewind, setDraft, addNote, queryClient])

  // Fork: a new conversation that starts as a copy of this one up to the end of this message's turn. Open it.
  const fork = useCallback(async (msgId: string) => {
    if (!activeConversationId || busy || isStreaming) return
    setBusy('fork')
    try {
      const res = await conversationsApi.fork(activeConversationId, { from_message_id: msgId })
      queryClient.invalidateQueries({ queryKey: ['conversations'] })
      setLastRewind(null)
      setNotes([])
      await reload(res.conversation_id)
      // A project conversation shows its title in the header of the project view
      if (inProject && res.title) useChatStore.setState({ projectConvTitle: res.title })
      addNote('info', `Forked into a new conversation${res.title ? `: ${res.title}` : ''}. The original is unchanged.`, forkNotes(res))
    } catch (err) {
      addNote('error', rewindErrorText(err, 'Could not fork this conversation.'))
    } finally {
      setBusy(null)
    }
  }, [activeConversationId, busy, isStreaming, inProject, queryClient, reload, addNote])

  // Summarize from here: nothing is removed; from this message on, the model reads a summary. The server's list now
  // has a `summary` row at that point, so reload to show it where it belongs.
  const summarize = useCallback(async (msgId: string) => {
    if (!activeConversationId || busy || isStreaming) return
    setBusy('summarize')
    setNotes([])
    try {
      await conversationsApi.summarizeFrom(activeConversationId, msgId)
      await reload(activeConversationId)
      addNote('info', 'Summary written. EVA reads it instead of the messages from here on; they stay on screen.')
    } catch (err) {
      addNote('error', rewindErrorText(err, 'Could not summarize from here.'))
    } finally {
      setBusy(null)
    }
  }, [activeConversationId, busy, isStreaming, reload, addNote])

  return {
    handleEditSend, handleRetry,
    // rewind, fork, summarize
    rewindFor, openRewind, closeRewind, finishRewind, undoRewind, fork, summarize, busy,
    lastRewind, notes, dismissNote,
  }
}

export type MessageActions = ReturnType<typeof useMessageActions>
