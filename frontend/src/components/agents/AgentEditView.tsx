import { useEffect, useRef, useState } from 'react'
import { Loader2, ChevronRight, Bot, Monitor, Copy, RotateCcw, Trash2, Check, X, AlertTriangle, Edit3, Search, Plus, Cpu, Database } from 'lucide-react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { agentsApi } from '@/api/agents'
import { providersApi, toolsApi } from '@/api/tools'
import { mcpApi } from '@/api/mcp'
import { projectsApi } from '@/api/projects'
import SearchableSelect from '@/components/ui/SearchableSelect'
import { chatReadyProviderOptions, modelOptions } from '@/lib/providers'
import { extractErrorDetail, parseProviderError } from '@/lib/errors'
import { DefaultMarks, ReadOnlyNotice } from '@/components/defaults/DefaultsBits'
import { deleteDefaultText } from '@/lib/defaults'
import { Switch } from '@/ui'
import ProviderFieldError from '@/components/ui/ProviderFieldError'
import SystemPromptField from '@/components/ui/SystemPromptField'
import type {
  SubagentConfigRequest,
  ProviderListItem, LiveModelOut, Tool, MCPConfig,
} from '@/types/api'
import { useChatStore } from '@/store/chatStore'
import { useSessionStore } from '@/store/sessionStore'

// ── Agent detail / edit (Level 2) ─────────────────────────────────────────────
export default function AgentEditView({
  agentName, onBack, onSaved,
}: {
  agentName: string | null   // null = create mode
  onBack:    () => void
  onSaved:   () => void
}) {
  const qc     = useQueryClient()
  const isEdit = agentName !== null
  const activeProjectId = useSessionStore(s => s.activeProjectId)
  const setViewAgent    = useChatStore(s => s.setViewAgent)
  const setViewAgentDetail = useChatStore(s => s.setViewAgentDetail)
  const toolPickerRef   = useRef<HTMLDivElement>(null)

  const { data: existing, isLoading: loadingAgent } = useQuery({
    queryKey: ['agent', agentName],
    queryFn:  () => agentsApi.getOne(agentName!),
    enabled:  isEdit,
    staleTime: 0,
  })

  const [name,          setName]         = useState('')
  const [description,   setDesc]         = useState('')
  const [systemPrompt,  setSysPrompt]    = useState('')
  const [editingPrompt, setEditingPrompt] = useState(false)
  const [promptSnapshot, setPromptSnapshot] = useState('')
  const [provider,      setProvider]     = useState('')
  const [model,         setModel]        = useState('')
  const [maxSteps,      setMaxSteps]     = useState(5)
  const [projectId,     setProjectId]    = useState(activeProjectId ?? '')
  const [selectedTools,   setSelectedTools]   = useState<string[]>([])
  const [selectedMcp,     setSelectedMcp]     = useState<string[]>([])
  const [toolPickerOpen,  setToolPickerOpen]  = useState(false)
  const [toolPickerSearch, setToolPickerSearch] = useState('')
  const [toolPickerSel,   setToolPickerSel]   = useState<string[]>([])
  const [fieldErrors,     setFieldErrors]     = useState<Record<string, string>>({})
  // Section 101 - why the server refused the provider (drives the "Add a key" shortcut)
  const [providerReason,  setProviderReason]  = useState<string | null>(null)
  const [serverError,   setServerError]  = useState<string | null>(null)
  const [deleteConfirm, setDeleteConfirm] = useState(false)
  const [resetConfirm,  setResetConfirm]  = useState(false)
  const [cloneMode,     setCloneMode]     = useState(false)
  const [cloneName,     setCloneName]     = useState('')
  const [cloneError,    setCloneError]    = useState<string | null>(null)
  const [initialised,   setInitialised]  = useState(!isEdit)

  // 64-B — default-agent project assignment warning
  const [showDefaultProjectWarning, setShowDefaultProjectWarning] = useState(false)
  const [pendingProjectId,          setPendingProjectId]          = useState<string | null>(null)

  // ORG-01: one of EVA's defaults is read-only except its settings (on/off, model, provider, step limit); copy it to change the rest
  const isDefault = !!existing?.is_default
  // True when any field differs from the saved value (only relevant in edit mode)
  const isDirty = !isEdit || !existing ? false : isDefault ? (
    provider    !== (existing.provider        ?? '')  ||
    model       !== (existing.model           ?? '')  ||
    maxSteps    !== (existing.max_steps       ?? 5)
  ) : (
    name        !== (existing.name            ?? '')  ||
    description !== (existing.description     ?? '')  ||
    systemPrompt !== (existing.system_prompt  ?? '')  ||
    provider    !== (existing.provider        ?? '')  ||
    model       !== (existing.model           ?? '')  ||
    maxSteps    !== (existing.max_steps       ?? 5)   ||
    JSON.stringify([...selectedTools].sort()) !== JSON.stringify([...(existing.tools ?? [])].sort()) ||
    JSON.stringify([...selectedMcp].sort())   !== JSON.stringify([...(existing.allowed_mcp_servers ?? [])].sort())
  )

  useEffect(() => {
    if (!existing || initialised) return
    setName(existing.name)
    setDesc(existing.description ?? '')
    setSysPrompt(existing.system_prompt ?? '')
    setProvider(existing.provider ?? '')
    setModel(existing.model ?? '')
    setMaxSteps(existing.max_steps ?? 5)
    setSelectedTools(existing.tools ?? [])
    setSelectedMcp(existing.allowed_mcp_servers ?? [])
    setInitialised(true)
  }, [existing, initialised])

  // Close tool picker on outside click
  useEffect(() => {
    if (!toolPickerOpen) return
    const handler = (e: MouseEvent) => {
      if (toolPickerRef.current && !toolPickerRef.current.contains(e.target as Node))
        setToolPickerOpen(false)
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [toolPickerOpen])

  // All available tools (for the tool picker)
  const { data: allTools = [] } = useQuery<Tool[]>({
    queryKey: ['tools-all'],
    queryFn:  toolsApi.listAll,
    staleTime: 60_000,
  })

  // Providers + live models
  const { data: providers = [], isLoading: provsLoading } = useQuery<ProviderListItem[]>({
    queryKey: ['providers'],
    queryFn:  providersApi.list,
    staleTime: 30_000,
  })
  const [liveModels,    setLiveModels]    = useState<LiveModelOut[]>([])
  const [modelsLoading, setModelsLoading] = useState(false)
  useEffect(() => {
    if (!provider) { setLiveModels([]); setModel(''); return }
    let cancelled = false
    setModelsLoading(true)
    providersApi.getModels(provider)
      .then(d  => { if (!cancelled) { setLiveModels(d.models); setModelsLoading(false) } })
      .catch(() => { if (!cancelled) { setLiveModels([]);       setModelsLoading(false) } })
    return () => { cancelled = true }
  }, [provider])

  const { data: mcpConfigs = [] } = useQuery({ queryKey: ['mcp-configs'], queryFn: () => mcpApi.list(), staleTime: 30_000 })
  const { data: projects   = [] } = useQuery({ queryKey: ['projects'],    queryFn: projectsApi.list,  staleTime: 60_000 })

  const { mutate: submit, isPending: saving } = useMutation({
    mutationFn: () => {
      const payload: SubagentConfigRequest = {
        name:                name.trim(),
        description:         description.trim()  || undefined,
        system_prompt:       systemPrompt.trim() || undefined,
        provider:            provider            || undefined,
        model:               model.trim()        || undefined,
        tools:               selectedTools.length > 0 ? selectedTools : undefined,
        max_steps:           maxSteps,
        allowed_mcp_servers: selectedMcp.length  > 0 ? selectedMcp   : null,
        project_id:          projectId           || undefined,
      }
      if (isEdit && existing?.is_default) {
        // a default takes its settings only, and only what changed (anything else is refused with the way to make a copy)
        // `name` is required by the request schema (the server ignores it on a default); null clears a provider or model override
        const changes: Record<string, string | number | null> = { name: agentName! }
        if (provider !== (existing.provider ?? '')) changes.provider = provider || null
        if (model.trim() !== (existing.model ?? '')) changes.model = model.trim() || null
        if (maxSteps !== (existing.max_steps ?? 5)) changes.max_steps = maxSteps
        return agentsApi.update(agentName!, changes as unknown as Partial<SubagentConfigRequest>)
      }
      return isEdit ? agentsApi.update(agentName!, payload) : agentsApi.create(payload)
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['agents'] }); qc.invalidateQueries({ queryKey: ['agent', agentName] }); onSaved() },
    onError: (err: unknown) => {
      const e = err as { status?: number; detail?: unknown }
      // Section 101 - a provider/model choice the server won't accept: show its own
      // sentence on the control it names, not a generic "Save failed".
      const problem = parseProviderError(err)
      if (problem) {
        setFieldErrors({ [problem.field === 'model' ? 'model' : 'provider']: problem.message })
        setProviderReason(problem.reason)
        return
      }
      if (e.status === 422 && Array.isArray(e.detail)) {
        const errs: Record<string, string> = {}
        for (const d of e.detail as Array<{ loc: string[]; msg: string }>)
          errs[d.loc[d.loc.length - 1] ?? 'form'] = d.msg
        setFieldErrors(errs)
      } else {
        setServerError(e.status === 404 ? 'Agent no longer exists.' : extractErrorDetail(err, 'Save failed. Please try again.'))
      }
    },
  })

  const { mutate: remove, isPending: removing } = useMutation({
    mutationFn: () => agentsApi.remove(agentName!),
    onSuccess:  () => { qc.invalidateQueries({ queryKey: ['agents'] }); qc.invalidateQueries({ queryKey: ['defaults'] }); onBack() },
    onError:    (err: unknown) => setServerError(extractErrorDetail(err, 'Delete failed.')),
  })

  // ORG-01: on/off, saved at once (off: it is never delegated to)
  const { mutate: setEnabled, isPending: switching } = useMutation({
    mutationFn: (enabled: boolean) => agentsApi.update(agentName!, { name: agentName!, enabled }),   // the schema requires name
    onSuccess:  () => { qc.invalidateQueries({ queryKey: ['agents'] }); qc.invalidateQueries({ queryKey: ['agent', agentName] }) },
    onError:    (err: unknown) => setServerError(extractErrorDetail(err, 'It could not be switched.')),
  })

  const { mutate: doReset, isPending: resetting } = useMutation({
    mutationFn: () => agentsApi.resetAgent(agentName!),
    // the answer is the agent as EVA ships it: put it in the cache first, so the form is filled from it (not from the old copy)
    onSuccess:  (fresh) => { qc.setQueryData(['agent', agentName], fresh); qc.invalidateQueries({ queryKey: ['agents'] }); setInitialised(false); setResetConfirm(false) },
    onError:    (err: unknown) => setServerError(extractErrorDetail(err, 'It could not be put back.')),
  })

  const { mutate: doClone, isPending: cloning } = useMutation({
    mutationFn: () => agentsApi.cloneAgent(agentName!, cloneName.trim()),
    onSuccess:  (copy) => { qc.invalidateQueries({ queryKey: ['agents'] }); setCloneMode(false); setCloneName(''); setViewAgentDetail(copy.name) },   // open the copy's page
    // the server says why (taken, starts with eva-, a default's name) and suggests another name
    onError:    (err: unknown) => setCloneError(extractErrorDetail(err, 'The copy could not be made.')),
  })

  // 64-B — clone default agent then assign project
  const { mutate: doCloneAndAssign, isPending: cloneAssigning } = useMutation({
    mutationFn: async () => {
      const proj    = (projects as { id: string; name: string }[]).find(p => p.id === pendingProjectId)
      const slug    = proj?.name.toLowerCase().replace(/[^a-z0-9]/g, '-').replace(/-+/g, '-').replace(/^-|-$/g, '') ?? 'project'
      const newName = `${agentName}-${slug}`
      await agentsApi.cloneAgent(agentName!, newName)
      await agentsApi.update(newName, { project_id: pendingProjectId! })
      return newName
    },
    onSuccess: (newName) => {
      qc.invalidateQueries({ queryKey: ['agents'] })
      setShowDefaultProjectWarning(false)
      setPendingProjectId(null)
      setViewAgentDetail(newName)   // navigate to the new clone (its page, not a chat with it)
    },
    onError: () => setServerError('Clone and assign failed. The name may already be taken.'),
  })

  const handleProjectChange = (pid: string) => {
    if (existing?.is_default && pid) {
      setPendingProjectId(pid)
      setShowDefaultProjectWarning(true)
      return
    }
    setProjectId(pid)
  }

  const handleSubmit = () => {
    const errs: Record<string, string> = {}
    if (!name.trim()) errs.name = 'Name is required'
    else if (!/^[a-z0-9_-]+$/.test(name.trim())) errs.name = 'Lowercase letters, numbers, hyphens, underscores only'
    if (maxSteps < 1 || maxSteps > 20) errs.max_steps = 'Must be 1–20'
    // Section 101 - the server rejects a provider override with no model (the run would
    // pair it with the session's model, which belongs to another provider).
    if (provider && !model.trim()) errs.model = 'A provider override needs a model too. Pick a model, or clear the provider to inherit from the session.'
    if (Object.keys(errs).length > 0) { setFieldErrors(errs); return }
    setFieldErrors({})
    setProviderReason(null)
    setServerError(null)
    submit()
  }

  const openToolPicker = () => {
    setToolPickerSel([])
    setToolPickerSearch('')
    setToolPickerOpen(true)
  }

  const confirmToolPicker = () => {
    setSelectedTools(prev => {
      const next = [...prev]
      for (const t of toolPickerSel) if (!next.includes(t)) next.push(t)
      return next
    })
    setToolPickerOpen(false)
  }

  const providerOptions = [
    { value: '', label: '— inherit from session —' },
    ...chatReadyProviderOptions(providers as ProviderListItem[], provider),
  ]

  if (isEdit && loadingAgent && !initialised) {
    return (
      <div className="detail">
        <div className="detail-body" style={{ display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
          <Loader2 size={20} className="u-spin" style={{ color: 'var(--text-3)' }} />
        </div>
      </div>
    )
  }

  // 64-B — default agent project warning dialog (modal overlay)
  if (showDefaultProjectWarning && pendingProjectId) {
    const projName = (projects as { id: string; name: string }[]).find(p => p.id === pendingProjectId)?.name ?? 'the project'
    return (
      <div className="detail">
        <div className="detail-body" style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', minHeight: 280 }}>
          <div style={{
            background: 'var(--surface-2)',
            border: '1px solid color-mix(in srgb, var(--warn) 35%, transparent)',
            borderRadius: 'var(--r-surf)',
            padding: 28,
            maxWidth: 440,
            width: '100%',
          }}>
            <div className="flex items-start gap-3 mb-4">
              <div style={{ width: 36, height: 36, borderRadius: 'var(--r-ctl)', background: 'color-mix(in srgb, var(--warn) 12%, transparent)', border: '1px solid color-mix(in srgb, var(--warn) 30%, transparent)', display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
                <AlertTriangle size={18} style={{ color: 'var(--warn)' }} />
              </div>
              <div>
                <p style={{ fontSize: 'var(--fs-md)', fontWeight: 600, color: 'var(--text)', marginBottom: 6 }}>
                  Default agents cannot be assigned to a project
                </p>
                <p style={{ fontSize: 'var(--fs-sm)', color: 'var(--text-2)', lineHeight: 1.6 }}>
                  <strong style={{ color: 'var(--text)' }}>{agentName}</strong> is a built-in EVA agent. To assign it to <strong style={{ color: 'var(--accent)' }}>{projName}</strong>, a clone will be created and assigned automatically.
                </p>
              </div>
            </div>
            <div className="flex items-center gap-2 justify-end">
              <button
                className="btn ghost"
                onClick={() => { setShowDefaultProjectWarning(false); setPendingProjectId(null) }}
                disabled={cloneAssigning}
              >
                Cancel
              </button>
              <button
                className="btn primary"
                onClick={() => doCloneAndAssign()}
                disabled={cloneAssigning}
              >
                {cloneAssigning
                  ? <><Loader2 size={11} className="u-spin" /> Cloning…</>
                  : <><Copy size={11} /> Create Clone &amp; Assign</>
                }
              </button>
            </div>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="detail">
      {/* Header */}
      <div className="detail-header">
        <button
          onClick={onBack}
          className="flex items-center gap-1 text-xs shrink-0"
          style={{ color: 'var(--text-3)', background: 'none', border: 'none', cursor: 'pointer', padding: '2px 6px 2px 0', marginRight: 4 }}
          onMouseEnter={e => (e.currentTarget.style.color = 'var(--text)')}
          onMouseLeave={e => (e.currentTarget.style.color = 'var(--text-3)')}
        >
          <ChevronRight size={11} style={{ transform: 'rotate(180deg)' }} /> Subagents
        </button>
        <div className="dh-icon" style={{ background: 'color-mix(in srgb, var(--neural) 12%, transparent)', borderColor: 'color-mix(in srgb, var(--neural) 25%, transparent)', color: 'var(--neural)' }}>
          <Bot size={20} />
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>
          <h2 className="dh-title" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            {isEdit ? name || agentName! : 'New Subagent'}
            {isEdit && <DefaultMarks isDefault={isDefault} enabled={existing?.enabled} />}
          </h2>
          <p className="dh-sub">
            {isEdit
              ? `${selectedTools.length} tools · max ${maxSteps} steps`
              : 'Configure a new sub-agent'}
          </p>
        </div>
        <div className="detail-actions">
          {isEdit && existing && (
            <span className="flex items-center gap-2" style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>
              {existing.enabled === false ? 'Off' : 'On'}
              <Switch checked={existing.enabled !== false} onCheckedChange={v => setEnabled(v)} disabled={switching}
                label={existing.enabled === false ? 'Turn this agent on' : 'Turn this agent off (it is never delegated to)'} />
            </span>
          )}
          {isEdit && (
            <button
              className="btn ghost"
              onClick={() => setViewAgent(agentName!, {
                systemPrompt: existing?.system_prompt ?? undefined,
                model:        existing?.model         ?? undefined,
                provider:     existing?.provider      ?? undefined,
              })}
              title="Open in chat"
            >
              <Monitor size={12} /> Run now
            </button>
          )}
          {isEdit && (
            <button
              className="btn ghost"
              onClick={() => { setCloneMode(m => !m); setCloneName(''); setCloneError(null) }}
              title={isDefault ? 'Make a copy of your own, to change it' : 'Clone this agent'}
              style={{ color: cloneMode ? 'var(--accent)' : undefined }}
            >
              <Copy size={12} /> {isDefault ? 'Make a copy' : 'Clone'}
            </button>
          )}
          {(!isEdit || isDirty) && (
            <button className="btn primary" onClick={handleSubmit} disabled={saving}>
              {saving ? <Loader2 size={12} className="u-spin" /> : <Check size={12} />}
              {saving ? 'Saving…' : isEdit ? 'Save' : 'Create'}
            </button>
          )}
          {/* Default agents: put back EVA's version (clears the model, provider, step limit and on/off chosen on it) */}
          {isEdit && isDefault && !resetConfirm && !deleteConfirm && (
            <button
              className="btn ghost"
              onClick={() => setResetConfirm(true)}
              style={{ border: '1px solid color-mix(in srgb, var(--warn) 40%, transparent)', color: 'var(--warn)' }}
              onMouseEnter={e => { e.currentTarget.style.background = 'color-mix(in srgb, var(--warn) 8%, transparent)'; e.currentTarget.style.borderColor = 'var(--warn)' }}
              onMouseLeave={e => { e.currentTarget.style.background = ''; e.currentTarget.style.borderColor = 'color-mix(in srgb, var(--warn) 40%, transparent)' }}
            >
              <RotateCcw size={12} /> Restore EVA&rsquo;s version
            </button>
          )}
          {isEdit && !deleteConfirm && !resetConfirm && (
            <button
              className="btn ghost"
              onClick={() => setDeleteConfirm(true)}
              style={{ border: '1px solid color-mix(in srgb, var(--bad) 50%, transparent)', color: 'var(--bad)' }}
              onMouseEnter={e => { e.currentTarget.style.background = 'color-mix(in srgb, var(--bad) 8%, transparent)'; e.currentTarget.style.borderColor = 'var(--bad)' }}
              onMouseLeave={e => { e.currentTarget.style.background = ''; e.currentTarget.style.borderColor = 'color-mix(in srgb, var(--bad) 50%, transparent)' }}
            >
              <Trash2 size={12} /> Delete
            </button>
          )}
        </div>
      </div>

      {/* Confirmations: under the header, so a long sentence never pushes its buttons out of view */}
          {isEdit && existing?.is_default && resetConfirm && (
            <div className="flex items-center gap-2 flex-wrap" style={{ padding: '10px 20px 12px', borderBottom: '1px solid var(--border)', background: 'color-mix(in srgb, var(--warn) 5%, transparent)', flexShrink: 0 }}>
              <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>Put back EVA&rsquo;s version? Your model, provider, step limit and on/off choices are cleared.</span>
              <button className="btn ghost" style={{ color: 'var(--warn)', borderColor: 'color-mix(in srgb, var(--warn) 40%, transparent)' }} onClick={() => doReset()} disabled={resetting}>
                {resetting ? <Loader2 size={11} className="u-spin" /> : <Check size={11} />} Yes, put it back
              </button>
              <button className="btn ghost" onClick={() => setResetConfirm(false)}>Cancel</button>
            </div>
          )}
          {isEdit && deleteConfirm && (
            <div className="flex items-center gap-2 flex-wrap" style={{ padding: '10px 20px 12px', borderBottom: '1px solid var(--border)', background: 'color-mix(in srgb, var(--bad) 5%, transparent)', flexShrink: 0 }}>
              <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>{isDefault ? deleteDefaultText('agent', agentName!) : 'Confirm delete?'}</span>
              <button className="btn danger" onClick={() => remove()} disabled={removing}>
                {removing ? <Loader2 size={11} className="u-spin" /> : <Check size={11} />} Yes, delete
              </button>
              <button className="btn ghost" onClick={() => setDeleteConfirm(false)}>Cancel</button>
            </div>
          )}
      {/* Clone inline panel */}
      {cloneMode && (
        <div style={{ padding: '10px 20px 12px', borderBottom: '1px solid var(--border)', background: 'color-mix(in srgb, var(--accent) 3%, transparent)', flexShrink: 0 }}>
          <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-2)', marginBottom: 8 }}>{isDefault ? 'Make a copy of' : 'Clone'} <strong style={{ fontFamily: 'var(--font-mono)' }}>{agentName}</strong> as your own agent (a name of your own: not starting with eva-, not one of EVA&rsquo;s defaults):</p>
          <div className="flex items-center gap-2">
            <input
              autoFocus
              className="form-input"
              style={{ width: 260, fontSize: 'var(--fs-sm)', fontFamily: 'var(--font-mono)' }}
              value={cloneName}
              onChange={e => { setCloneName(e.target.value.replace(/\s+/g, '_').toLowerCase()); setCloneError(null) }}
              onKeyDown={e => {
                if (e.key === 'Enter') {
                  const t = cloneName.trim()
                  if (!t) return
                  if (!/^[a-z0-9_-]+$/.test(t)) { setCloneError('Lowercase, numbers, hyphens, underscores only'); return }
                  doClone()
                }
                if (e.key === 'Escape') { setCloneMode(false); setCloneName('') }
              }}
              placeholder={`${agentName}-mine`}
            />
            <button
              className="btn ghost"
              onClick={() => {
                const t = cloneName.trim()
                if (!t) return
                if (!/^[a-z0-9_-]+$/.test(t)) { setCloneError('Lowercase, numbers, hyphens, underscores only'); return }
                doClone()
              }}
              disabled={!cloneName.trim() || cloning}
            >
              {cloning ? <Loader2 size={11} className="u-spin" /> : <Check size={11} />} {isDefault ? 'Make the copy' : 'Clone'}
            </button>
            <button className="btn ghost" onClick={() => { setCloneMode(false); setCloneName('') }}>Cancel</button>
          </div>
          {cloneError && <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--bad)', marginTop: 4 }}>{cloneError}</p>}
        </div>
      )}

      {/* Body */}
      <div className="detail-body" style={{ maxWidth: 'none' }}>
        {serverError && (
          <div
            className="flex items-center gap-2 px-3 py-2 rounded-lg text-xs mb-4"
            style={{ background: 'color-mix(in srgb, var(--bad) 8%, transparent)', border: '1px solid color-mix(in srgb, var(--bad) 20%, transparent)', color: 'var(--bad)' }}
          >
            <AlertTriangle size={11} /> {serverError}
          </div>
        )}

        {isDefault && <ReadOnlyNotice kind="agent" onCopy={() => { setCloneMode(true); setCloneName(''); setCloneError(null) }} />}

        {/* ── Section 1: Identity ── */}
        <div className="form-section">
          {!isEdit && (
            <div className="form-row">
              <label>Name *</label>
              <input
                className={`form-input font-mono${fieldErrors.name ? ' border-[var(--bad)]' : ''}`}
                value={name}
                onChange={e => setName(e.target.value)}
                placeholder="researcher"
              />
              {fieldErrors.name && <p className="text-xs mt-1" style={{ color: 'var(--bad)' }}>{fieldErrors.name}</p>}
            </div>
          )}
          <div className="form-row">
            <label>Role / Description</label>
            <textarea
              className="form-input"
              rows={4}
              value={description}
              readOnly={isDefault}
              onChange={e => setDesc(e.target.value)}
              placeholder="Brief summary shown to the orchestrator when choosing this agent…"
              style={{ resize: 'vertical', fontFamily: 'inherit' }}
            />
          </div>
          <div className="form-row" style={{ marginBottom: 0 }}>
            {/* Label row with inline edit controls */}
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 6 }}>
              <span style={{ fontSize: 'var(--fs-xs)', textTransform: 'uppercase', letterSpacing: '0.08em', color: 'var(--text-3)', fontWeight: 600 }}>
                System Prompt
              </span>
              {isDefault ? null : !editingPrompt ? (
                <button
                  className="icon-btn"
                  style={{ width: 22, height: 22, padding: 0 }}
                  title="Edit system prompt"
                  onClick={() => { setPromptSnapshot(systemPrompt); setEditingPrompt(true) }}
                >
                  <Edit3 size={11} />
                </button>
              ) : (
                <div className="flex items-center gap-1.5">
                  <button
                    className="btn ghost"
                    style={{ fontSize: 'var(--fs-xs)', padding: '3px 9px' }}
                    onClick={() => { setSysPrompt(promptSnapshot); setEditingPrompt(false) }}
                  >
                    Cancel
                  </button>
                  <button
                    className="btn primary"
                    style={{ fontSize: 'var(--fs-xs)', padding: '3px 9px' }}
                    onClick={() => setEditingPrompt(false)}
                  >
                    <Check size={10} /> Save
                  </button>
                </div>
              )}
            </div>
            <SystemPromptField
              value={systemPrompt}
              onChange={setSysPrompt}
              context="agent"
              rows={20}
              showEnhance
              readOnly={!editingPrompt}
              placeholder="You are a specialist. Your job is to…"
            />
          </div>
        </div>

        {/* ── Section 2: Model ── */}
        <div className="form-section">
          <h3>Model</h3>
          <div className="form-row">
            <label>Provider</label>
            <SearchableSelect
              value={provider}
              onChange={v => { setProvider(v); setModel(''); setFieldErrors(f => ({ ...f, provider: '', model: '' })); setProviderReason(null) }}
              options={providerOptions}
              placeholder={provsLoading ? '— loading…' : '— inherit from session —'}
              loading={provsLoading}
            />
            {fieldErrors.provider && <ProviderFieldError message={fieldErrors.provider} reason={providerReason} />}
          </div>
          <div className="form-row">
            <label>Model</label>
            {provider ? (
              <SearchableSelect
                value={model}
                onChange={v => { setModel(v); setFieldErrors(f => ({ ...f, model: '' })) }}
                options={modelOptions(liveModels as LiveModelOut[], model, !modelsLoading)}
                placeholder={modelsLoading ? '— loading models…' : '— select model —'}
                loading={modelsLoading}
              />
            ) : (
              <SearchableSelect
                value=""
                onChange={() => {}}
                options={[{ value: '', label: '— inherit from session —' }]}
                placeholder="— inherit from session —"
                disabled
              />
            )}
            {fieldErrors.model && <ProviderFieldError message={fieldErrors.model} />}
          </div>
          <div className="form-row" style={{ marginBottom: 0 }}>
            <label>Max Steps: {maxSteps}</label>
            <input
              type="range" min={1} max={20}
              value={maxSteps}
              onChange={e => setMaxSteps(Number(e.target.value))}
              className="w-full accent-[var(--neural)]"
            />
            <div className="flex justify-between" style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', marginTop: 2 }}>
              <span>1</span><span>20</span>
            </div>
          </div>
        </div>

        {/* ── Section 3: Tools ── */}
        <div className="form-section">
          {existing?.is_default ? (
            /* Read-only tools notice for built-in agents */
            <div>
              <h3>Tools <span style={{ color: 'var(--text-3)', fontWeight: 400, fontSize: 'var(--fs-xs)' }}>· {selectedTools.length === 0 ? 'all available' : selectedTools.length}</span></h3>
              {selectedTools.length === 0 && <p className="desc">No restriction — agent has access to all tools.</p>}
              {selectedTools.length > 0 && (
                <div style={{ marginTop: 10 }}>
                  {selectedTools.map(t => (
                    <div key={t} className="tool-row" style={{ opacity: 0.65 }}>
                      <Cpu size={13} style={{ color: 'var(--neural)', flexShrink: 0 }} />
                      <span className="tr-name">{t}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ) : (
            /* Editable tools for custom agents */
            <div>
          <div ref={toolPickerRef} className="flex items-center mb-3" style={{ position: 'relative' }}>
            <h3 style={{ margin: 0 }}>Tools <span style={{ color: 'var(--text-3)', fontWeight: 400, fontSize: 'var(--fs-xs)' }}>· {selectedTools.length === 0 ? 'all available' : selectedTools.length}</span></h3>
            <button
              className="btn ghost"
              style={{ marginLeft: 'auto' }}
              onClick={openToolPicker}
            >
              <Plus size={12} /> Add tool
            </button>

            {/* Tool picker popover */}
            {toolPickerOpen && (() => {
              const filtered = (allTools as Tool[]).filter(t =>
                !selectedTools.includes(t.name) &&
                (t.name.toLowerCase().includes(toolPickerSearch.toLowerCase()) ||
                 t.description.toLowerCase().includes(toolPickerSearch.toLowerCase()))
              )
              return (
                <div
                  style={{
                    position: 'absolute', top: 'calc(100% + 6px)', right: 0,
                    width: 360, zIndex: 50,
                    background: 'var(--surface-2)',
                    border: '1px solid var(--border)',
                    borderRadius: 'var(--r-surf)',
                    boxShadow: 'var(--shadow-pop)',
                    display: 'flex', flexDirection: 'column',
                    maxHeight: 380,
                  }}
                >
                  {/* Search */}
                  <div style={{ padding: '10px 12px 8px', borderBottom: '1px solid var(--border)', flexShrink: 0 }}>
                    <div className="search-field">
                      <Search size={13} />
                      <input
                        autoFocus
                        placeholder="Search tools…"
                        value={toolPickerSearch}
                        onChange={e => setToolPickerSearch(e.target.value)}
                      />
                      {toolPickerSearch && (
                        <button className="icon-btn" style={{ width: 18, height: 18 }} onClick={() => setToolPickerSearch('')}>
                          <X size={11} />
                        </button>
                      )}
                    </div>
                  </div>

                  {/* List */}
                  <div style={{ flex: 1, overflowY: 'auto', padding: '6px 0' }}>
                    {filtered.length === 0 && (
                      <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', textAlign: 'center', padding: '16px 0' }}>
                        {toolPickerSearch ? 'No tools match' : 'All tools already added'}
                      </p>
                    )}
                    {filtered.map(t => {
                      const checked = toolPickerSel.includes(t.name)
                      return (
                        <div
                          key={t.name}
                          onClick={() => setToolPickerSel(prev =>
                            checked ? prev.filter(x => x !== t.name) : [...prev, t.name]
                          )}
                          style={{
                            display: 'flex', alignItems: 'center', gap: 10,
                            padding: '7px 14px', cursor: 'pointer',
                            background: checked ? 'color-mix(in srgb, var(--neural) 8%, transparent)' : 'transparent',
                          }}
                          onMouseEnter={e => { if (!checked) e.currentTarget.style.background = 'var(--surface-3)' }}
                          onMouseLeave={e => { e.currentTarget.style.background = checked ? 'color-mix(in srgb, var(--neural) 8%, transparent)' : 'transparent' }}
                        >
                          <div style={{
                            width: 16, height: 16, borderRadius: 4, flexShrink: 0,
                            border: `1.5px solid ${checked ? 'var(--neural)' : 'var(--border)'}`,
                            background: checked ? 'var(--neural)' : 'transparent',
                            display: 'flex', alignItems: 'center', justifyContent: 'center',
                          }}>
                            {checked && <Check size={10} style={{ color: '#fff' }} />}
                          </div>
                          <div style={{ flex: 1, minWidth: 0 }}>
                            <div style={{ fontSize: 'var(--fs-sm)', fontFamily: 'var(--font-mono)', color: 'var(--text)', fontWeight: 500 }}>{t.name}</div>
                            <div style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{t.description}</div>
                          </div>
                          <span className="chip chip-sm" style={{ fontSize: 'var(--fs-xs)', flexShrink: 0, background: t.type === 'mcp' ? 'color-mix(in srgb, var(--accent) 10%, transparent)' : 'color-mix(in srgb, var(--neural) 10%, transparent)', color: t.type === 'mcp' ? 'var(--accent)' : 'var(--neural)', border: 'none' }}>{t.type}</span>
                        </div>
                      )
                    })}
                  </div>

                  {/* Footer */}
                  <div style={{ padding: '8px 12px', borderTop: '1px solid var(--border)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexShrink: 0 }}>
                    <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>
                      {toolPickerSel.length > 0 ? `${toolPickerSel.length} selected` : 'Select tools'}
                    </span>
                    <div className="flex gap-2">
                      <button className="btn ghost" onClick={() => setToolPickerOpen(false)}>Cancel</button>
                      <button className="btn primary" onClick={confirmToolPicker} disabled={toolPickerSel.length === 0}>
                        <Check size={11} /> Add {toolPickerSel.length > 0 ? toolPickerSel.length : ''}
                      </button>
                    </div>
                  </div>
                </div>
              )
            })()}
          </div>

          {selectedTools.length === 0 && (
            <p className="desc">No restriction — agent has access to all tools.</p>
          )}
          {selectedTools.map(t => (
            <div key={t} className="tool-row">
              <Cpu size={13} style={{ color: 'var(--neural)', flexShrink: 0 }} />
              <span className="tr-name">{t}</span>
              <button
                className="icon-btn"
                onClick={() => setSelectedTools(prev => prev.filter(x => x !== t))}
                title="Remove"
              >
                <X size={12} />
              </button>
            </div>
          ))}
            </div>
          )}
        </div>

        {/* ── Section 4: MCP Servers ── */}
        <div className="form-section">
          <h3>MCP Servers <span style={{ color: 'var(--text-3)', fontWeight: 400, fontSize: 'var(--fs-xs)' }}>· {selectedMcp.length === 0 ? 'all' : selectedMcp.length + ' scoped'}</span></h3>
          <p className="desc">{isDefault ? (selectedMcp.length === 0 ? 'All your enabled MCP servers.' : 'Set by EVA.') : 'Leave empty to allow access to all your enabled MCP servers.'}</p>
          {selectedMcp.map(s => (
            <div key={s} className="tool-row">
              <Database size={13} style={{ color: 'var(--accent)', flexShrink: 0 }} />
              <span className="tr-name">{s}</span>
              {!isDefault && <button
                className="icon-btn"
                onClick={() => setSelectedMcp(prev => prev.filter(x => x !== s))}
                title="Remove"
              >
                <X size={12} />
              </button>}
            </div>
          ))}
          {!isDefault && (mcpConfigs as MCPConfig[]).filter(c => !selectedMcp.includes(c.name)).length > 0 && (
            <div className="flex flex-wrap gap-1.5 mt-2">
              {(mcpConfigs as MCPConfig[]).filter(c => !selectedMcp.includes(c.name)).map(c => (
                <button
                  key={c.name}
                  className="btn ghost"
                  style={{ fontSize: 'var(--fs-xs)', padding: '3px 10px' }}
                  onClick={() => setSelectedMcp(prev => [...prev, c.name])}
                >
                  <Plus size={10} /> {c.name}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* ── Section 5: Project scope ── */}
        <div className="form-section">
          <h3>Project Scope</h3>
          <div className="form-row" style={{ marginBottom: 0 }}>
            <label>Project (optional)</label>
            <select
              className="form-input"
              value={projectId}
              onChange={e => handleProjectChange(e.target.value)}
            >
              <option value="">— no project —</option>
              {(projects as { id: string; name: string }[]).map(p => (
                <option key={p.id} value={p.id}>{p.name}</option>
              ))}
            </select>
          </div>
        </div>

      </div>
    </div>
  )
}
