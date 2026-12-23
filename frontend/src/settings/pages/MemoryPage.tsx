import { useQuery } from '@tanstack/react-query'
import { Brain } from 'lucide-react'
import { conversationsApi } from '@/api/conversations'
import { useChatStore } from '@/store/chatStore'
import { useSessionStore } from '@/store/sessionStore'
import RewindSettings from '@/components/panels/RewindSettings'
import { Badge, SettingRow, Switch } from '@/ui'
import { Page, Section } from '../Page'

/** Settings > Memory: what EVA remembers between turns and chats, and what a rewind does with what it learned. */
export default function MemoryPage() {
  const config = useSessionStore(s => s.config)
  const setConfig = useSessionStore(s => s.setConfig)
  const activeConvId = useChatStore(s => s.activeConversationId)
  const agentOn = config.agent_memory_enabled ?? true

  // Agent memory belongs to the project of the open chat (Q-02); a chat outside a project has none. The session's old scope key is ignored.
  const { data: activeConv } = useQuery({
    queryKey: ['conversation', activeConvId],
    queryFn: () => conversationsApi.get(activeConvId!),
    enabled: !!activeConvId && agentOn,
    staleTime: 60_000,
  })
  const projectScope = activeConv?.project_id ?? null

  return (
    <Page title="Memory" lead="What EVA remembers between turns and chats." session>
      <SettingRow rowId="chat-memory" title="Chat memory" scope="New chats" help="Facts about you that EVA remembers across conversations."
        control={<Switch label="Chat memory" checked={config.user_memory_enabled ?? true} onCheckedChange={v => setConfig({ user_memory_enabled: v })} />} />

      <SettingRow rowId="agent-memory" title="Agent memory" scope="New chats" help="What EVA learns while it works, kept for the project the chat belongs to. A chat outside a project has none."
        control={<Switch label="Agent memory" checked={agentOn} onCheckedChange={v => setConfig({ agent_memory_enabled: v })} />}>
        {agentOn && projectScope && (
          <div className="u-fbrow" style={{ gridColumn: '1 / -1' }}>
            <Brain size={14} aria-hidden className="u-faint" />
            <span className="u-faint">Scope:</span> <code className="u-mono">{projectScope}</code>
            <Badge tone="accent">AUTO</Badge>
          </div>
        )}
      </SettingRow>

      <Section title="Rewind" summary="what a rewind does with what EVA learned">
        <div data-row="rewind-memory"><RewindSettings /></div>
      </Section>
    </Page>
  )
}
