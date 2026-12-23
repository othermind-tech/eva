import { useState } from 'react'
import { Bot, ChevronRight, Copy, RotateCcw, Trash2, Check, X, AlertTriangle } from 'lucide-react'
import type { SubagentConfigResponse } from '@/types/api'
import { extractErrorDetail } from '@/lib/errors'
import { DefaultMarks } from '@/components/defaults/DefaultsBits'
import { deleteDefaultText } from '@/lib/defaults'

// ── Per-card row in agents list ────────────────────────────────────────────────
export default function AgentListCard({
  agent, onEdit,
  onClone, onReset, onDelete, projectBadge,
}: {
  agent:        SubagentConfigResponse
  onEdit:       () => void
  /** resolves when the copy is made; a refusal (taken, eva-..., a default's name) keeps the form open with the server's reason */
  onClone:      (newName: string) => Promise<unknown>
  onReset:      () => void
  onDelete:     () => void
  projectBadge?: string   // optional project name chip (64-D)
}) {
  const [cloneMode,    setCloneMode]    = useState(false)
  const [cloneName,    setCloneName]    = useState('')
  const [cloneError,   setCloneError]   = useState<string | null>(null)
  const [confirmReset, setConfirmReset] = useState(false)
  const [confirmDel,   setConfirmDel]   = useState(false)

  const submitClone = () => {
    const t = cloneName.trim()
    if (!t) return
    if (!/^[a-z0-9_-]+$/.test(t)) { setCloneError('Lowercase, numbers, hyphens, underscores only'); return }
    setCloneError(null)
    onClone(t).then(
      () => { setCloneMode(false); setCloneName('') },
      err => setCloneError(extractErrorDetail(err, 'The copy could not be made.')),
    )
  }

  return (
    <div
      className="kn-card"
      style={{
        cursor: 'pointer',
        borderColor: agent.is_default ? 'color-mix(in srgb, var(--accent) 15%, transparent)' : undefined,
      }}
    >
      <div className="kn-head" onClick={onEdit}>
        <div className="row-icon" style={{ background: 'color-mix(in srgb, var(--neural) 12%, transparent)', color: 'var(--neural)', width: 32, height: 32, borderRadius: 'var(--r-ctl)', flexShrink: 0 }}>
          <Bot size={14} />
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <span style={{ fontSize: 'var(--fs-md)', fontWeight: 500, color: 'var(--text)' }}>
              {agent.name}
            </span>
            <DefaultMarks isDefault={agent.is_default} enabled={agent.enabled} />
            {projectBadge && (
              <span style={{ fontSize: 'var(--fs-xs)', fontWeight: 600, padding: '1px 6px', borderRadius: '999px', background: 'color-mix(in srgb, var(--ok) 10%, transparent)', color: 'var(--ok)', border: '1px solid color-mix(in srgb, var(--ok) 25%, transparent)', flexShrink: 0, maxWidth: 80, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {projectBadge}
              </span>
            )}
          </div>
          <div style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>
            {agent.description
              ? `${agent.description.slice(0, 60)}${agent.description.length > 60 ? '…' : ''}`
              : 'No description'
            } · {agent.tools?.length ?? 0} tools
          </div>
        </div>
        <span className="chip chip-sm" style={{ background: 'color-mix(in srgb, var(--neural) 12%, transparent)', color: 'var(--neural)', border: '1px solid color-mix(in srgb, var(--neural) 25%, transparent)', flexShrink: 0 }}>
          {agent.max_steps} steps
        </span>
        {/* Action buttons — stopPropagation so they don't trigger onEdit */}
        <div className="flex items-center" style={{ gap: 1 }} onClick={e => e.stopPropagation()}>
          <button
            className="icon-btn"
            title={agent.is_default ? 'Make a copy of your own, to change it' : 'Clone agent'}
            style={{ width: 26, height: 26, padding: 0, color: cloneMode ? 'var(--accent)' : undefined }}
            onClick={() => { setCloneMode(m => !m); setCloneName(''); setCloneError(null); setConfirmReset(false); setConfirmDel(false) }}
          ><Copy size={13} /></button>
          {agent.is_default && (
            <button
              className="icon-btn"
              title="Restore EVA's version"
              style={{ width: 26, height: 26, padding: 0 }}
              onMouseEnter={e => (e.currentTarget.style.color = 'var(--warn)')}
              onMouseLeave={e => (e.currentTarget.style.color = '')}
              onClick={() => { setConfirmReset(true); setConfirmDel(false); setCloneMode(false) }}
            ><RotateCcw size={13} /></button>
          )}
          {(
            <button
              className="icon-btn"
              title="Delete"
              style={{ width: 26, height: 26, padding: 0 }}
              onMouseEnter={e => (e.currentTarget.style.color = 'var(--bad)')}
              onMouseLeave={e => (e.currentTarget.style.color = '')}
              onClick={() => { setConfirmDel(true); setConfirmReset(false); setCloneMode(false) }}
            ><Trash2 size={13} /></button>
          )}
        </div>
        <ChevronRight size={14} style={{ color: 'var(--text-3)', flexShrink: 0 }} onClick={onEdit} />
      </div>

      {/* Clone inline */}
      {cloneMode && (
        <div style={{ padding: '8px 14px 10px', borderTop: '1px solid var(--border)', background: 'color-mix(in srgb, var(--accent) 3%, transparent)' }}>
          <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-2)', marginBottom: 6 }}>{agent.is_default ? 'Make a copy of your own' : 'Clone as new custom agent'} (not starting with eva-, not one of EVA&rsquo;s defaults):</p>
          <div className="flex items-center gap-2">
            <input
              autoFocus
              className="form-input"
              style={{ flex: 1, fontSize: 'var(--fs-xs)', fontFamily: 'var(--font-mono)' }}
              value={cloneName}
              onChange={e => { setCloneName(e.target.value.replace(/\s+/g, '_').toLowerCase()); setCloneError(null) }}
              onKeyDown={e => { if (e.key === 'Enter') submitClone(); if (e.key === 'Escape') { setCloneMode(false); setCloneName('') } }}
              placeholder={`${agent.name}-mine`}
            />
            <button className="btn ghost" onClick={submitClone} disabled={!cloneName.trim()}>
              <Check size={11} /> Clone
            </button>
            <button className="icon-btn" onClick={() => { setCloneMode(false); setCloneName('') }}><X size={12} /></button>
          </div>
          {cloneError && <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--bad)', marginTop: 4 }}>{cloneError}</p>}
        </div>
      )}

      {/* Reset inline confirm */}
      {confirmReset && (
        <div className="flex items-center gap-2" style={{ padding: '8px 14px', borderTop: '1px solid var(--border)', background: 'color-mix(in srgb, var(--warn) 5%, transparent)' }}>
          <RotateCcw size={11} style={{ color: 'var(--warn)', flexShrink: 0 }} />
          <span style={{ flex: 1, fontSize: 'var(--fs-xs)', color: 'var(--text-2)' }}>Put back EVA&rsquo;s version? Your model, provider, step limit and on/off choices are cleared.</span>
          <button className="btn ghost" style={{ fontSize: 'var(--fs-xs)', color: 'var(--warn)', borderColor: 'color-mix(in srgb, var(--warn) 40%, transparent)' }} onClick={() => { onReset(); setConfirmReset(false) }}>
            <Check size={10} /> Reset
          </button>
          <button className="btn ghost" style={{ fontSize: 'var(--fs-xs)' }} onClick={() => setConfirmReset(false)}>Cancel</button>
        </div>
      )}

      {/* Delete inline confirm */}
      {confirmDel && (
        <div className="flex items-center gap-2" style={{ padding: '8px 14px', borderTop: '1px solid var(--border)', background: 'color-mix(in srgb, var(--bad) 5%, transparent)' }}>
          <AlertTriangle size={11} style={{ color: 'var(--bad)', flexShrink: 0 }} />
          <span style={{ flex: 1, fontSize: 'var(--fs-xs)', color: 'var(--text-2)' }}>{agent.is_default ? deleteDefaultText('agent', agent.name) : <>Delete <strong style={{ color: 'var(--text)' }}>{agent.name}</strong>?</>}</span>
          <button className="btn danger" style={{ fontSize: 'var(--fs-xs)' }} onClick={() => { onDelete(); setConfirmDel(false) }}>
            <Check size={10} /> Delete
          </button>
          <button className="btn ghost" style={{ fontSize: 'var(--fs-xs)' }} onClick={() => setConfirmDel(false)}>Cancel</button>
        </div>
      )}
    </div>
  )
}
