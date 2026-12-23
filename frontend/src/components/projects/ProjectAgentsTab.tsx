import { useState } from 'react'
import { Bot, Plus, Loader2 } from 'lucide-react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { agentsApi } from '@/api/agents'
import { useChatStore } from '@/store/chatStore'
import AgentListCard from '@/components/agents/AgentListCard'

export default function ProjectAgentsTab({ projectId }: { projectId: string }) {
  const qc                 = useQueryClient()
  const setViewAgents      = useChatStore(s => s.setViewAgents)
  const setViewAgentDetail = useChatStore(s => s.setViewAgentDetail)
  const [filterKind, setFilterKind] = useState<'all' | 'default' | 'custom'>('all')

  const { data: agents = [], isLoading } = useQuery({
    queryKey: ['agents', projectId],
    queryFn:  () => agentsApi.list(projectId),
    staleTime: 30_000,
  })

  const { mutate: doReset } = useMutation({
    mutationFn: (name: string) => agentsApi.resetAgent(name),
    onSuccess:  () => qc.invalidateQueries({ queryKey: ['agents'] }),
  })
  const { mutateAsync: doClone } = useMutation({
    mutationFn: ({ name, newName }: { name: string; newName: string }) =>
      agentsApi.cloneAgent(name, newName),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['agents'] }),
  })
  const { mutate: doDelete } = useMutation({
    mutationFn: (name: string) => agentsApi.remove(name),
    onSuccess:  () => { qc.invalidateQueries({ queryKey: ['agents'] }); qc.invalidateQueries({ queryKey: ['defaults'] }) },
  })

  // Navigate to agent edit: switch view mode then open the detail form
  const goToAgent = (name: string) => { setViewAgents(); setViewAgentDetail(name) }

  const defaultCount = agents.filter(a =>  a.is_default).length
  const customCount  = agents.filter(a => !a.is_default).length

  const visible =
    filterKind === 'default' ? agents.filter(a =>  a.is_default) :
    filterKind === 'custom'  ? agents.filter(a => !a.is_default) :
    agents

  if (isLoading) return (
    <div className="flex items-center gap-2 text-xs" style={{ color: 'var(--text-3)' }}>
      <Loader2 size={12} className="u-spin" /> Loading…
    </div>
  )
  if (agents.length === 0) return (
    <div className="flex flex-col items-center gap-3 py-10 text-center">
      <Bot size={24} style={{ color: 'var(--text-3)' }} />
      <p className="text-xs" style={{ color: 'var(--text-3)' }}>No agents scoped to this project yet.</p>
      <button className="btn ghost" onClick={() => goToAgent('__new__')}>
        <Plus size={12} /> Create agent
      </button>
    </div>
  )

  const FILTER_TABS: { key: 'all' | 'default' | 'custom'; label: string; count: number }[] = [
    { key: 'custom',  label: 'Custom',  count: customCount   },
    { key: 'default', label: 'Default', count: defaultCount  },
    { key: 'all',     label: 'All',     count: agents.length },
  ]

  return (
    <div>
      {/* ── Header: filter (left) + New Agent (right) ── */}
      <div className="flex items-center justify-between mb-3" style={{ gap: 8 }}>

        {/* Segmented pill filter */}
        <div style={{
          display: 'inline-flex', alignItems: 'center',
          background: 'var(--surface-2)',
          border: '1px solid var(--border)',
          borderRadius: 'var(--r-ctl)', padding: 2, gap: 1,
        }}>
          {FILTER_TABS.map(({ key, label, count }) => {
            const active = filterKind === key
            return (
              <button
                key={key}
                onClick={() => setFilterKind(key)}
                style={{
                  display: 'flex', alignItems: 'center', gap: 5,
                  padding: '3px 10px', borderRadius: 'var(--r-ctl)', border: 'none',
                  fontSize: 'var(--fs-xs)', fontWeight: active ? 600 : 400,
                  cursor: 'pointer',
                  background: active ? 'var(--surface-3)' : 'transparent',
                  color:      active ? 'var(--text)' : 'var(--text-3)',
                  transition: 'background 100ms ease, color 100ms ease',
                }}
              >
                {label}
                <span style={{
                  fontSize: 'var(--fs-xs)', fontWeight: 600, minWidth: 14, textAlign: 'center',
                  padding: '0 4px', borderRadius: '999px',
                  background: active ? 'color-mix(in srgb, var(--accent) 15%, transparent)' : 'color-mix(in srgb, var(--text) 6%, transparent)',
                  color:      active ? 'var(--accent)'   : 'var(--text-3)',
                  transition: 'background 100ms ease, color 100ms ease',
                }}>
                  {count}
                </span>
              </button>
            )
          })}
        </div>

        {/* New Agent button */}
        <button className="btn primary" onClick={() => goToAgent('__new__')}>
          <Plus size={12} /> New Agent
        </button>
      </div>

      {/* Empty filtered state */}
      {visible.length === 0 && (
        <div className="flex flex-col items-center gap-2 py-10 text-center">
          <Bot size={20} style={{ color: 'var(--text-3)' }} />
          <p className="text-xs" style={{ color: 'var(--text-3)' }}>
            No {filterKind} agents in this project.
          </p>
        </div>
      )}

      {/* Agent cards */}
      {visible.map(a => (
        <AgentListCard
          key={a.name}
          agent={a}
          onEdit={() => goToAgent(a.name)}
          onClone={(newName) => doClone({ name: a.name, newName })}
          onReset={() => doReset(a.name)}
          onDelete={() => doDelete(a.name)}
        />
      ))}
    </div>
  )
}
