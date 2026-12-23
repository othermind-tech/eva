import { useChatStore } from '@/store/chatStore'

// A project chat keeps `viewMode: 'projects'` (with `projectConvId` set), so "is a chat on screen" is not just `viewMode === 'conversation'`.

/** A chat is on screen: an ordinary one, or one opened inside a project. */
export const useChatOpen = (): boolean => useChatStore(s => s.viewMode === 'conversation' || (s.viewMode === 'projects' && !!s.projectConvId))

/** One of a project's own pages is on screen, with no chat open: the run of a chat just left does not belong there. */
export const useOnProjectPage = (): boolean => useChatStore(s => s.viewMode === 'projects' && !s.projectConvId)
