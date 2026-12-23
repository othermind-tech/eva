import { useState } from 'react'
import { Loader2, ChevronRight, Check, Trash2, Monitor, Copy, Power, Play, AlertTriangle, X, Clock, ShieldQuestion } from 'lucide-react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { daemonsApi } from '@/api/daemons'
import { projectsApi } from '@/api/projects'
import type { DaemonConfig } from '@/types/api'
import { scheduleLabel, type DaemonTriggerState } from './daemonFormat'
import DaemonLifecycleBadge from './DaemonLifecycleBadge'
import { Badge } from '@/ui'
import DeleteDaemonDialog from './DeleteDaemonDialog'
import { triggerSentence, useDaemonTrigger } from '@/hooks/useDaemonTrigger'
import { extractErrorDetail } from '@/lib/errors'
import { useReviewApproval, useWaitDetails, useWaitingDaemon } from '@/hooks/useDaemonApprovals'
import { Button } from '@/ui'

// ── Daemon list card ──────────────────────────────────────────────────────────
export default function DaemonListCard({
  daemon, onEdit, onDelete, onMonitor,
}: {
  daemon:    DaemonConfig
  onEdit:    () => void
  onDelete:  () => void
  onMonitor: () => void
}) {
  const qc = useQueryClient()
  // Q-15 — a run of this daemon that waits for the user's answer
  const waitingRun = useWaitingDaemon(daemon.name)
  const waitInfo = useWaitDetails(waitingRun)
  const { review, busy } = useReviewApproval()
  const [triggerState, setTriggerState] = useState<DaemonTriggerState>('idle')
  const [triggerNote,  setTriggerNote]  = useState('')
  const daemonTrigger = useDaemonTrigger()
  const [confirmDel,   setConfirmDel]   = useState(false)
  const [toggleError,  setToggleError]  = useState<string | null>(null)

  const { mutate: doToggle, isPending: toggling } = useMutation({
    mutationFn: (enabled: boolean) =>
      daemonsApi.update(daemon.name, {
        name:          daemon.name,
        system_prompt: daemon.system_prompt,
        enabled,
      }),
    onSuccess: () => {
      setToggleError(null)
      qc.invalidateQueries({ queryKey: ['daemons'] })
    },
    onError: (err: unknown) => {
      const e = err as { status?: number }
      const msg = e.status === 403
        ? 'Project is paused — resume the project to enable or disable this daemon.'
        : 'Failed to update daemon status. Please try again.'
      setToggleError(msg)
      setTimeout(() => setToggleError(null), 6000)
    },
  })

  // ── Clone state ──────────────────────────────────────────────
  const [cloneOpen,      setCloneOpen]      = useState(false)
  const [cloneName,      setCloneName]      = useState('')
  const [cloneProjectId, setCloneProjectId] = useState('')
  const [cloneError,     setCloneError]     = useState<string | null>(null)

  const { data: projects = [] } = useQuery<import('@/api/projects').Project[]>({
    queryKey:  ['projects'],
    queryFn:   projectsApi.list,
    staleTime: 60_000,
    enabled:   cloneOpen,
  })

  const { mutate: cloneDaemon, isPending: cloning } = useMutation({
    mutationFn: () => daemonsApi.cloneDaemon(daemon.name, cloneName.trim(), cloneProjectId || undefined),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['daemons'] })
      setCloneOpen(false); setCloneName(''); setCloneProjectId(''); setCloneError(null)
    },
    onError: (err: unknown) => {
      const e = err as { status?: number }
      setCloneError(e.status === 409 ? `A daemon named "${cloneName.trim()}" already exists.` : 'Clone failed. Please try again.')
    },
  })

  const handleCloneSubmit = (ev: React.MouseEvent) => {
    ev.stopPropagation()
    const t = cloneName.trim()
    if (!t) { setCloneError('Name is required'); return }
    if (!/^[a-z0-9_-]+$/.test(t)) { setCloneError('Lowercase, numbers, hyphens, underscores only'); return }
    setCloneError(null)
    cloneDaemon()
  }

  const handleTrigger = async (e: React.MouseEvent) => {
    e.stopPropagation()
    if (triggerState === 'loading') return
    setTriggerState('loading')
    try {
      const outcome = await daemonTrigger.trigger(daemon.name)
      if (outcome.kind === 'declined') { setTriggerState('idle'); return }
      setTriggerNote(outcome.kind === 'started' ? 'Triggered — running in background' : triggerSentence(outcome))
      setTriggerState('ok')
      setTimeout(() => setTriggerState('idle'), 3000)
    } catch (err: unknown) {
      const e = err as { status?: number }
      setTriggerNote(extractErrorDetail(err, 'Trigger failed — check daemon is enabled'))
      setTriggerState('error')
      setTimeout(() => setTriggerState('idle'), 3000)
      if (e.status === 403) {
        setToggleError('Cannot trigger — project is paused. Resume the project first.')
        setTimeout(() => setToggleError(null), 6000)
      }
    }
  }

  const ls = daemon.lifecycle_status

  return (
    <div className="kn-card" style={{ opacity: daemon.enabled ? 1 : 0.7 }}>
      <div className="kn-head" onClick={onEdit}>
        <div className="row-icon" style={{ background: 'color-mix(in srgb, var(--accent) 10%, transparent)', color: 'var(--accent)', width: 32, height: 32, borderRadius: 'var(--r-ctl)', flexShrink: 0 }}>
          <Clock size={14} />
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>
          <span style={{ fontSize: 'var(--fs-md)', fontWeight: 500, color: 'var(--text)' }}>
            {daemon.name}
          </span>
          {daemon.execution_mode === 'script' && <Badge className="u-script-badge">{daemon.script_name ? `Script: ${daemon.script_name}` : 'Script'}</Badge>}
          <div style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>
            {daemon.description
              ? `${daemon.description.slice(0, 60)}${daemon.description.length > 60 ? '…' : ''}`
              : 'No description'
            } · {scheduleLabel(daemon)}
          </div>
        </div>
        <DaemonLifecycleBadge status={daemon.lifecycle_status} />
        {!!daemon.queued_runs && <Badge>{daemon.queued_runs} waiting</Badge>}
        {/* Actions — stopPropagation so they don't trigger onEdit */}
        <div className="flex items-center" style={{ gap: 1 }} onClick={e => e.stopPropagation()}>
          {/* Power toggle — disabled when project_paused */}
          {ls === 'project_paused' ? (
            <span
              title="Project is paused — resume the project to re-enable this daemon"
              style={{
                width: 26, height: 26, padding: 0, display: 'flex', alignItems: 'center', justifyContent: 'center',
                color: 'var(--warn)', opacity: 0.55, cursor: 'not-allowed', flexShrink: 0,
              }}
            >
              <Power size={13} />
            </span>
          ) : (
            <button
              className="icon-btn"
              title={daemon.enabled ? 'Disable' : 'Enable'}
              disabled={toggling}
              style={{ width: 26, height: 26, padding: 0, color: daemon.enabled ? 'var(--ok)' : 'var(--text-3)' }}
              onMouseEnter={e => { if (!toggling) e.currentTarget.style.color = daemon.enabled ? 'var(--bad)' : 'var(--ok)' }}
              onMouseLeave={e => { if (!toggling) e.currentTarget.style.color = daemon.enabled ? 'var(--ok)' : 'var(--text-3)' }}
              onClick={() => doToggle(!daemon.enabled)}
            >{toggling ? <Loader2 size={13} className="u-spin" /> : <Power size={13} />}</button>
          )}
          {/* Clone / Duplicate */}
          <button
            className="icon-btn"
            title="Duplicate daemon"
            style={{ width: 26, height: 26, padding: 0, color: cloneOpen ? 'var(--neural)' : 'var(--text-3)' }}
            onMouseEnter={e => { if (!cloneOpen) e.currentTarget.style.color = 'var(--neural)' }}
            onMouseLeave={e => { if (!cloneOpen) e.currentTarget.style.color = 'var(--text-3)' }}
            onClick={e => { e.stopPropagation(); setCloneOpen(o => !o); setCloneName(`${daemon.name}-copy`); setCloneProjectId(daemon.project_id ?? ''); setCloneError(null) }}
          ><Copy size={13} /></button>
          {/* Monitor — open execution viewer */}
          <button
            className="icon-btn"
            title="Open in chat"
            style={{ width: 26, height: 26, padding: 0 }}
            onMouseEnter={e => (e.currentTarget.style.color = 'var(--accent)')}
            onMouseLeave={e => (e.currentTarget.style.color = '')}
            onClick={() => onMonitor()}
          ><Monitor size={13} /></button>
          {/* Trigger */}
          {ls === 'project_paused' ? (
            <span
              title="Cannot trigger — project is paused. Resume the project first."
              style={{ width: 26, height: 26, padding: 0, display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--warn)', opacity: 0.55, cursor: 'not-allowed', flexShrink: 0 }}
            >
              <Play size={13} />
            </span>
          ) : (
            <button
              className="icon-btn"
              title="Trigger now"
              disabled={triggerState === 'loading'}
              style={{ width: 26, height: 26, padding: 0, color: triggerState === 'ok' ? 'var(--ok)' : triggerState === 'error' ? 'var(--bad)' : 'var(--text-3)' }}
              onMouseEnter={e => { if (triggerState === 'idle') e.currentTarget.style.color = 'var(--accent)' }}
              onMouseLeave={e => { if (triggerState === 'idle') e.currentTarget.style.color = 'var(--text-3)' }}
              onClick={handleTrigger}
            >
              {triggerState === 'loading' ? <Loader2 size={13} className="u-spin" />
               : triggerState === 'ok'    ? <Check size={13} />
               : triggerState === 'error' ? <AlertTriangle size={13} />
               : <Play size={13} />}
            </button>
          )}
          {/* Delete */}
          <button
            className="icon-btn"
            title="Delete"
            style={{ width: 26, height: 26, padding: 0 }}
            onMouseEnter={e => (e.currentTarget.style.color = 'var(--bad)')}
            onMouseLeave={e => (e.currentTarget.style.color = '')}
            onClick={() => setConfirmDel(true)}
          ><Trash2 size={13} /></button>
        </div>
        <ChevronRight size={14} style={{ color: 'var(--text-3)', flexShrink: 0 }} onClick={onEdit} />
      </div>

      {/* A run of this daemon waits for the user's answer (Q-15): its own line, so the header keeps its room */}
      {waitingRun && (
        <div className="u-inline-note u-warn u-card-wait" role="note">
          <ShieldQuestion size={14} aria-hidden />
          <span className="u-grow">Waiting for your approval{waitInfo?.toolName ? ` to use ${waitInfo.toolName}` : ''}</span>
          <Button size="sm" variant="primary" loading={busy === waitingRun.execution_id}
            onClick={() => { void review({ executionId: waitingRun.execution_id, conversationId: waitingRun.conversation_id, token: waitInfo?.token }) }}>Review</Button>
        </div>
      )}

      {/* Trigger feedback */}
      {triggerState === 'ok' && (
        <div className="flex items-center gap-2 px-3 py-1.5 text-xs"
          style={{ background: 'color-mix(in srgb, var(--ok) 7%, transparent)', borderTop: '1px solid color-mix(in srgb, var(--ok) 15%, transparent)', color: 'var(--ok)' }}>
          <Check size={10} /> {triggerNote}
        </div>
      )}
      {triggerState === 'error' && (
        <div className="flex items-center gap-2 px-3 py-1.5 text-xs"
          style={{ background: 'color-mix(in srgb, var(--bad) 7%, transparent)', borderTop: '1px solid color-mix(in srgb, var(--bad) 15%, transparent)', color: 'var(--bad)' }}>
          <AlertTriangle size={10} /> {triggerNote}
        </div>
      )}

      {/* Toggle error banner */}
      {toggleError && (
        <div className="flex items-center gap-2 px-3 py-2 text-xs"
          style={{ background: 'color-mix(in srgb, var(--warn) 8%, transparent)', borderTop: '1px solid color-mix(in srgb, var(--warn) 20%, transparent)', color: 'var(--warn)' }}>
          <AlertTriangle size={11} style={{ flexShrink: 0 }} />
          <span style={{ flex: 1 }}>{toggleError}</span>
          <button
            onClick={() => setToggleError(null)}
            style={{ color: 'var(--text-3)', background: 'none', border: 'none', cursor: 'pointer', padding: 0, display: 'flex' }}
          ><X size={11} /></button>
        </div>
      )}

      {/* Clone popover */}
      {cloneOpen && (
        <div
          style={{ padding: '10px 14px', borderTop: '1px solid var(--border)', background: 'color-mix(in srgb, var(--neural) 3%, transparent)', display: 'flex', flexDirection: 'column', gap: 8 }}
          onClick={e => e.stopPropagation()}
        >
          <span style={{ fontSize: 'var(--fs-xs)', fontWeight: 600, color: 'var(--neural)' }}>Duplicate daemon</span>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            <input
              autoFocus
              value={cloneName}
              onChange={e => { setCloneName(e.target.value.replace(/\s+/g, '-').toLowerCase()); setCloneError(null) }}
              onKeyDown={e => { if (e.key === 'Enter') handleCloneSubmit(e as unknown as React.MouseEvent); if (e.key === 'Escape') setCloneOpen(false) }}
              placeholder={`${daemon.name}-copy`}
              style={{
                width: '100%', fontSize: 'var(--fs-xs)', padding: '6px 10px', borderRadius: 'var(--r-ctl)', outline: 'none', fontFamily: 'var(--font-mono)',
                background: 'var(--surface-2)', border: `1px solid ${cloneError ? 'color-mix(in srgb, var(--bad) 40%, transparent)' : 'var(--border)'}`, color: 'var(--text)',
              }}
            />
            <select
              value={cloneProjectId}
              onChange={e => setCloneProjectId(e.target.value)}
              style={{
                width: '100%', fontSize: 'var(--fs-xs)', padding: '6px 10px', borderRadius: 'var(--r-ctl)', outline: 'none',
                background: 'var(--surface-2)', border: '1px solid var(--border)', color: cloneProjectId ? 'var(--text)' : 'var(--text-3)',
              }}
            >
              <option value="">— same project —</option>
              {(projects as import('@/api/projects').Project[]).filter(p => p.status !== 'archived').map(p => (
                <option key={p.id} value={p.id}>{p.name}</option>
              ))}
            </select>
            {cloneError && <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--bad)', margin: 0 }}>{cloneError}</p>}
          </div>
          <div style={{ display: 'flex', gap: 6 }}>
            <button
              className="btn"
              disabled={cloning || !cloneName.trim()}
              onClick={handleCloneSubmit}
              style={{ fontSize: 'var(--fs-xs)', background: 'color-mix(in srgb, var(--neural) 12%, transparent)', border: '1px solid color-mix(in srgb, var(--neural) 30%, transparent)', color: 'var(--neural)', display: 'flex', alignItems: 'center', gap: 4, padding: '5px 10px', borderRadius: 'var(--r-ctl)' }}
            >
              {cloning ? <Loader2 size={10} className="u-spin" /> : <Copy size={10} />}
              {cloning ? 'Duplicating…' : 'Duplicate'}
            </button>
            <button
              className="btn ghost"
              onClick={e => { e.stopPropagation(); setCloneOpen(false) }}
              style={{ fontSize: 'var(--fs-xs)' }}
            >Cancel</button>
          </div>
          <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', margin: 0 }}>
            The duplicate will be <strong style={{ color: 'var(--text-2)' }}>disabled</strong> — enable it when ready.
          </p>
        </div>
      )}

      {daemonTrigger.dialog}
      {/* Delete: says that the run history goes too, and offers Pause instead */}
      <DeleteDaemonDialog open={confirmDel} name={daemon.name} paused={ls === 'paused'}
        onDelete={() => { onDelete(); setConfirmDel(false) }} onClose={() => setConfirmDel(false)} />
    </div>
  )
}
