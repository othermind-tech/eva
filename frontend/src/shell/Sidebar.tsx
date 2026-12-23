import { FolderOpen, MessageSquare, PanelLeftClose } from 'lucide-react'
import { useChatStore } from '@/store/chatStore'
import { IconButton, logoFor, useResolvedTheme } from '@/ui'
import AccountMenu from './AccountMenu'
import ChatList from './ChatList'
import ProjectList from './ProjectList'
import type { ServerState } from './useServerStatus'

export type SidebarMode = 'chat' | 'projects'

/** The sidebar: logo, the Chat | Projects toggle, the list for the chosen mode, and the account menu. On narrow windows it is a drawer. */
export default function Sidebar({ mode, onMode, server, onClose, onCollapse, onCapabilities }: {
  mode: SidebarMode
  onMode: (m: SidebarMode) => void
  server: ServerState
  /** Closes the drawer after you pick something (narrow windows). */
  onClose: () => void
  /** The hide button: hides the sidebar on a wide window, closes the drawer on a narrow one. */
  onCollapse: () => void
  onCapabilities: () => void
}) {
  const setViewWelcome = useChatStore(s => s.setViewWelcome)
  const setViewConversation = useChatStore(s => s.setViewConversation)
  const theme = useResolvedTheme()

  const switchMode = (m: SidebarMode) => {
    if (m === mode) return
    onMode(m)
    if (m === 'chat') setViewConversation()   // the main area goes back to the chat when you come back from projects
  }

  return (
    <aside className="u-sidebar">
      <div className="u-sb-head">
        <button type="button" className="u-brand" aria-label="About EVA" onClick={() => { setViewWelcome(); onClose() }}>
          <img src={logoFor(theme)} alt="EVA" width={34} height={34} />
        </button>
        <span className="u-grow" />
        <IconButton label="Hide sidebar" onClick={onCollapse}><PanelLeftClose size={16} /></IconButton>
      </div>
      <div className="u-mode-toggle" role="group" aria-label="Mode">
        <button type="button" aria-pressed={mode === 'chat'} onClick={() => switchMode('chat')}><MessageSquare size={14} /> Chat</button>
        <button type="button" aria-pressed={mode === 'projects'} onClick={() => switchMode('projects')}><FolderOpen size={14} /> Projects</button>
      </div>
      {mode === 'chat' ? <ChatList onNavigate={onClose} /> : <ProjectList onNavigate={onClose} />}
      <AccountMenu server={server} onNavigate={onClose} onCapabilities={onCapabilities} />
    </aside>
  )
}
