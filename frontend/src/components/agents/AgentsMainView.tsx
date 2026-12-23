import { useChatStore } from '@/store/chatStore'
import AgentEditView from './AgentEditView'
import AgentsListView from './AgentsListView'

// ── Agents — 2-level router ───────────────────────────────────────────────────
export default function AgentsMainView() {
  const agentBrowseId      = useChatStore(s => s.agentBrowseId)
  const setViewAgents      = useChatStore(s => s.setViewAgents)
  const setViewAgentDetail = useChatStore(s => s.setViewAgentDetail)

  if (agentBrowseId !== null) {
    return (
      <AgentEditView
        key={agentBrowseId}   // a fresh form per agent (e.g. after making a copy, the copy's page opens)
        agentName={agentBrowseId === '__new__' ? null : agentBrowseId}
        onBack={setViewAgents}
        onSaved={setViewAgents}
      />
    )
  }
  return (
    <AgentsListView
      onEdit={(name) => setViewAgentDetail(name)}
      onCreate={() => setViewAgentDetail('__new__')}
    />
  )
}
