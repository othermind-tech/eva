import type { ReactNode } from 'react'
import { BookOpen, Bot, Brain, Clock, FileCode, Plug2, Wand2, Webhook, Wrench, type LucideIcon } from 'lucide-react'
import ToolsPanel from '@/components/panels/ToolsPanel'
import { useChatStore, type ViewMode } from '@/store/chatStore'

/* Capabilities: the global managers that used to be icons on the rail. Each entry still opens the same screen (the chat store's view mode);
   the screens themselves are rebuilt in phase 5. Tools is the tool browser that used to sit at the bottom of the session settings page; it still
   uses the chat store's 'settings' view mode, which no longer shows the old session-settings page (Settings is a window now). */
const ENTRIES: { mode: ViewMode; label: string; icon: LucideIcon; open: 'tools' | 'mcp' | 'skills' | 'agents' | 'daemons' | 'scripts' | 'hooks' | 'memory' | 'rag' }[] = [
  { mode: 'settings', label: 'Tools', icon: Wrench, open: 'tools' },
  { mode: 'mcp', label: 'MCP servers', icon: Plug2, open: 'mcp' },
  { mode: 'skills', label: 'Skills', icon: Wand2, open: 'skills' },
  { mode: 'agents', label: 'Sub-agents', icon: Bot, open: 'agents' },
  { mode: 'daemons', label: 'Daemons', icon: Clock, open: 'daemons' },
  { mode: 'scripts', label: 'Scripts', icon: FileCode, open: 'scripts' },
  { mode: 'hooks', label: 'Hooks', icon: Webhook, open: 'hooks' },
  { mode: 'memory', label: 'Memory', icon: Brain, open: 'memory' },
  { mode: 'rag', label: 'Knowledge base', icon: BookOpen, open: 'rag' },
]

export const CAPABILITY_MODES = new Set<ViewMode>(ENTRIES.map(e => e.mode))

export function useOpenCapabilities() {
  return useChatStore(s => s.setViewMCP)
}

/** Capabilities page frame: a list of the managers on the left (a scrolling strip on narrow windows) and the chosen manager on the right. */
export default function CapsLayout({ children }: { children: ReactNode }) {
  const viewMode = useChatStore(s => s.viewMode)
  const setters = {
    tools: useChatStore(s => s.setViewSettings), mcp: useChatStore(s => s.setViewMCP), skills: useChatStore(s => s.setViewSkills), agents: useChatStore(s => s.setViewAgents), daemons: useChatStore(s => s.setViewDaemons), scripts: useChatStore(s => s.setViewScripts),
    hooks: useChatStore(s => s.setViewHooks), memory: useChatStore(s => s.setViewMemory), rag: useChatStore(s => s.setViewRAG),
  }
  return (
    <div className="u-caps">
      <nav className="u-subnav" aria-label="Capabilities">
        <h3>Capabilities</h3>
        {ENTRIES.map(e => (
          <button key={e.mode} type="button" aria-current={viewMode === e.mode || undefined} onClick={() => setters[e.open]()}>
            <e.icon size={15} aria-hidden /> {e.label}
          </button>
        ))}
      </nav>
      <div className="u-view-host">{viewMode === 'settings' ? <ToolsPanel /> : children}</div>
    </div>
  )
}
