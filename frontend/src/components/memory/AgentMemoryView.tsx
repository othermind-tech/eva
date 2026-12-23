import { useState } from 'react'
import { Loader2, Search, X, Database, Lock, Trash2 } from 'lucide-react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { memoryApi } from '@/api/memory'
import { formatDate } from '@/lib/utils'
import { useChatStore } from '@/store/chatStore'
import { ClearMemoryDialog } from './ClearMemoryDialog'

// ── Agent memory view ─────────────────────────────────────────────────────────
export default function AgentMemoryView() {
  const memoryScope    = useChatStore(s => s.memoryScope)
  const setMemoryScope = useChatStore(s => s.setMemoryScope)

  const qc = useQueryClient()
  const [search, setSearch] = useState('')
  const [clearing, setClearing] = useState(false)

  const { data: scopes = [] } = useQuery({
    queryKey: ['memory-agent-scopes'],
    queryFn:  memoryApi.listAgentScopes,
  })

  const { data: entries = [], isLoading } = useQuery({
    queryKey: ['memory-agent', memoryScope],
    queryFn:  () => memoryApi.getAgentEntries(memoryScope),
    enabled:  !!memoryScope,
  })

  const displayed = search.trim()
    ? entries.filter(e => e.content.toLowerCase().includes(search.toLowerCase()) || (e.key ?? '').toLowerCase().includes(search.toLowerCase()))
    : entries

  return (
    <div className="detail-body" style={{ maxWidth: 'none' }}>
      {/* Scope selector + search row */}
      <div className="flex items-center gap-3 mb-4 flex-wrap">
        {/* Scope dropdown */}
        <div className="flex items-center gap-2 shrink-0">
          <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', fontWeight: 500 }}>Scope</span>
          <select
            value={memoryScope}
            onChange={e => setMemoryScope(e.target.value)}
            className="form-input"
            style={{ fontSize: 'var(--fs-xs)', fontFamily: 'var(--font-mono)', minWidth: 140, padding: '4px 8px' }}
          >
            {scopes.length === 0 && <option value={memoryScope}>{memoryScope || 'default'}</option>}
            {scopes.map(s => (
              <option key={s.scope_key} value={s.scope_key}>
                {s.scope_key} ({s.entry_count})
              </option>
            ))}
          </select>
        </div>

        {/* Search */}
        <div className="search-field flex-1" style={{ minWidth: 160 }}>
          <Search size={13} />
          <input
            placeholder="Search entries…"
            value={search}
            onChange={e => setSearch(e.target.value)}
          />
          {search && (
            <button className="icon-btn" style={{ width: 18, height: 18 }} onClick={() => setSearch('')}>
              <X size={11} />
            </button>
          )}
        </div>

        {/* Clear this scope (2026-12-09): the backend clears every entry of one scope behind confirm=true */}
        {entries.length > 0 && (
          <button className="btn ghost shrink-0" style={{ color: 'var(--bad)', fontSize: 'var(--fs-xs)' }} onClick={() => setClearing(true)} title="Delete every entry in this scope">
            <Trash2 size={12} /> Clear scope
          </button>
        )}
      </div>

      {/* Loading */}
      {isLoading && (
        <div className="flex items-center justify-center gap-2 py-10" style={{ color: 'var(--text-3)', fontSize: 'var(--fs-sm)' }}>
          <Loader2 size={16} className="u-spin" /> Loading…
        </div>
      )}

      {/* Empty */}
      {!isLoading && displayed.length === 0 && (
        <div className="flex flex-col items-center gap-3 py-14 text-center">
          <Database size={28} style={{ color: 'var(--text-3)' }} />
          <p style={{ fontSize: 'var(--fs-sm)', color: 'var(--text-3)' }}>
            {search
              ? `No entries match "${search}"`
              : scopes.length === 0
              ? 'No agent memory scopes yet.'
              : `No entries in scope "${memoryScope}".`}
          </p>
          {!search && scopes.length === 0 && (
            <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', maxWidth: 280, lineHeight: 1.6 }}>
              Agent memory is written automatically during conversations.
            </p>
          )}
        </div>
      )}

      {/* Entry rows */}
      {!isLoading && displayed.map(e => (
        <div key={e.id} className="kn-card">
          <div className="kn-head">
            <div className="row-icon" style={{ background: 'color-mix(in srgb, var(--neural) 12%, transparent)', color: 'var(--neural)', width: 32, height: 32, borderRadius: 'var(--r-ctl)', flexShrink: 0 }}>
              <Database size={14} />
            </div>
            <div style={{ flex: 1, minWidth: 0 }}>
              {e.key && (
                <p style={{ fontSize: 'var(--fs-xs)', fontFamily: 'var(--font-mono)', color: 'var(--neural)', marginBottom: 2 }}>{e.key}</p>
              )}
              <p style={{ fontSize: 'var(--fs-sm)', color: 'var(--text)', lineHeight: 1.6 }}>{e.content}</p>
              <div className="flex items-center gap-2 mt-1.5">
                {e.sensitive && (
                  <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--warn)', background: 'color-mix(in srgb, var(--warn) 8%, transparent)', border: '1px solid color-mix(in srgb, var(--warn) 20%, transparent)', borderRadius: '999px', padding: '0 6px', display: 'inline-flex', alignItems: 'center', gap: 3 }}>
                    <Lock size={9} /> Sensitive
                  </span>
                )}
                <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>
                  {formatDate(e.updated_at ?? e.created_at ?? '')}
                </span>
              </div>
            </div>
          </div>
        </div>
      ))}

      <ClearMemoryDialog open={clearing} onClose={() => setClearing(false)}
        title={`Clear the memory of “${memoryScope}”?`} confirmLabel="Clear scope"
        text={`All ${entries.length} ${entries.length === 1 ? 'entry' : 'entries'} in this agent memory scope will be deleted.`}
        onConfirm={async () => {
          await memoryApi.clearAgentScope(memoryScope)
          void qc.invalidateQueries({ queryKey: ['memory-agent', memoryScope] })
          void qc.invalidateQueries({ queryKey: ['memory-summary'] })
          // an emptied scope leaves the list: move to one that is still there, so the page and the dropdown agree
          const left = await qc.fetchQuery({ queryKey: ['memory-agent-scopes'], queryFn: memoryApi.listAgentScopes, staleTime: 0 })
          if (!left.some(sc => sc.scope_key === memoryScope) && left[0]) setMemoryScope(left[0].scope_key)
        }} />
    </div>
  )
}
