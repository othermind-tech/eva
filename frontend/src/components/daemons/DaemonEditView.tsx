import { useEffect, useState } from 'react'
import { Loader2, ChevronDown, ChevronRight, Clock, Check, Edit3, Trash2, Play, RefreshCw, AlertTriangle, Pause, History, Zap, RotateCcw, X } from 'lucide-react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { daemonsApi } from '@/api/daemons'
import { providersApi, toolsApi } from '@/api/tools'
import SearchableSelect from '@/components/ui/SearchableSelect'
import { chatReadyProviderOptions, modelOptions } from '@/lib/providers'
import { parseProviderError } from '@/lib/errors'
import ProviderFieldError from '@/components/ui/ProviderFieldError'
import SystemPromptField from '@/components/ui/SystemPromptField'
import type {
  ProviderListItem, LiveModelOut, Tool,
  DaemonConfig, DaemonConfigRequest,
} from '@/types/api'
import { projectsApi } from '@/api/projects'
import { formatDate } from '@/lib/utils'
import { serverTime } from '@/lib/serverTime'
import { useSessionStore } from '@/store/sessionStore'
import { formatInterval, formatRelativeTime, isScheduled, lateText, scheduleLabel, skipReason, skipSlot, type DaemonTriggerState } from './daemonFormat'
import DaemonClockSchedule from './DaemonClockSchedule'
import { Badge } from '@/ui'
import DaemonLifecycleBadge from './DaemonLifecycleBadge'
import DaemonRunHistoryTab from './DaemonRunHistoryTab'
import { useDaemonTrigger } from '@/hooks/useDaemonTrigger'
import DeleteDaemonDialog from './DeleteDaemonDialog'
import DaemonWebhookSection from './DaemonWebhookSection'
import DaemonScriptSection from './DaemonScriptSection'

function DaemonToggle({ value, onChange }: { value: boolean; onChange: (v: boolean) => void }) {
  return (
    <div
      onClick={() => onChange(!value)}
      style={{ width: 32, height: 16, borderRadius: '999px', background: value ? 'var(--accent)' : 'var(--surface-3)', position: 'relative', cursor: 'pointer', flexShrink: 0, transition: 'background 0.2s' }}
    >
      <div style={{ position: 'absolute', top: 2, width: 12, height: 12, borderRadius: '50%', background: '#fff', left: value ? 18 : 2, transition: 'left 0.2s' }} />
    </div>
  )
}

// ── Daemon detail / edit (Level 2) ────────────────────────────────────────────
export default function DaemonEditView({
  daemonName, onBack, onSaved,
}: {
  daemonName: string | null
  onBack:     () => void
  onSaved:    () => void
}) {
  const qc    = useQueryClient()
  const isEdit = daemonName !== null
  const activeProjectId = useSessionStore(s => s.activeProjectId)

  const { data: existing, isLoading: loadingDaemon } = useQuery<DaemonConfig>({
    queryKey:  ['daemon', daemonName],
    queryFn:   () => daemonsApi.getOne(daemonName!),
    enabled:   isEdit,
    staleTime: 0,
  })

  // Form fields
  const [name,            setName]         = useState('')
  const [description,     setDesc]         = useState('')
  const [systemPrompt,    setSysPrompt]    = useState('')
  const [triggerMessage,  setTriggerMsg]   = useState('')
  const [provider,        setProvider]     = useState('')
  const [model,           setModel]        = useState('')
  const [projectId,       setProjectId]    = useState(activeProjectId ?? '')
  const [kind,            setKind]         = useState<'standard' | 'supervisor'>('standard')
  // P-05a: 'script' runs a saved script with no model call; the prompt, model and tool fields are then not used
  const [mode,            setMode]         = useState<'agent' | 'script'>('agent')
  const [scriptName,      setScriptName]   = useState('')
  const [maxSteps,        setMaxSteps]     = useState(5)
  const [intervalMode,    setIntervalMode] = useState<'manual' | 'interval' | 'clock'>('manual')
  const [cron,            setCron]         = useState('')
  const [cronTz,          setCronTz]       = useState('')
  const [cronProblem,     setCronProblem]  = useState<string | null>(null)
  const [intervalSeconds, setIntervalSecs] = useState<number>(3600)
  const [enabled,         setEnabled]      = useState(true)
  const [selectedTools,   setSelectedTools] = useState<string[]>([])
  const [selectedEvents,  setSelectedEvents] = useState<string[]>([])
  const [retryOnFailure,  setRetryOnFailure] = useState(true)
  const [maxRetries,      setMaxRetries]    = useState(3)
  const [retryDelaySecs,  setRetryDelaySecs] = useState(300)
  const [toolsOpen,       setToolsOpen]    = useState(false)
  const [eventsOpen,      setEventsOpen]   = useState(false)
  const [retryOpen,       setRetryOpen]    = useState(false)
  const [webhookOpen,     setWebhookOpen]  = useState(false)
  const [activeTab,       setActiveTab]    = useState<'config' | 'history'>('config')
  const [fieldErrors,     setFieldErrors]  = useState<Record<string, string>>({})
  // Section 101 - why the server refused the provider (drives the "Add a key" shortcut)
  const [providerReason,  setProviderReason] = useState<string | null>(null)
  const [serverError,     setServerError]  = useState<string | null>(null)
  const [deleteConfirm,   setDeleteConfirm] = useState(false)
  const [triggerState,    setTriggerState]  = useState<DaemonTriggerState>('idle')
  const [okLabel,         setOkLabel]       = useState('Triggered!')
  const daemonTrigger = useDaemonTrigger()
  const [initialised,     setInitialised]   = useState(!isEdit)
  const [editingDesc,          setEditingDesc]         = useState(false)
  const [descSnapshot,         setDescSnapshot]         = useState('')
  const [editingDaemonPrompt,  setEditingDaemonPrompt]  = useState(false)
  const [daemonPromptSnapshot, setDaemonPromptSnapshot] = useState('')

  // True when any field differs from the saved daemon config
  const isDirty = !isEdit || !existing ? false : (
    name            !== (existing.name                  ?? '')   ||
    description     !== (existing.description           ?? '')   ||
    systemPrompt    !== (existing.system_prompt         ?? '')   ||
    triggerMessage  !== (existing.trigger_message       ?? '')   ||
    provider        !== (existing.provider              ?? '')   ||
    model           !== (existing.model                 ?? '')   ||
    maxSteps        !== (existing.max_steps             ?? 5)    ||
    kind            !== (existing.kind === 'supervisor' ? 'supervisor' : 'standard') ||
    mode            !== (existing.execution_mode ?? 'agent') ||
    scriptName      !== (existing.script_name ?? '') ||
    enabled         !== (existing.enabled               ?? true) ||
    retryOnFailure  !== (existing.retry_on_failure      ?? true) ||
    maxRetries      !== (existing.max_retries           ?? 3)    ||
    retryDelaySecs  !== (existing.retry_delay_seconds   ?? 300)  ||
    (intervalMode === 'interval' ? intervalSeconds : null) !== (existing.run_interval_seconds ?? null) ||
    (intervalMode === 'clock' ? cron.trim() : '') !== (existing.schedule_cron ?? '') ||
    (intervalMode === 'clock' ? cronTz.trim() : '') !== (existing.schedule_cron ? (existing.schedule_timezone ?? '') : '') ||
    JSON.stringify([...selectedTools].sort())  !== JSON.stringify([...(existing.tools               ?? [])].sort()) ||
    JSON.stringify([...selectedEvents].sort()) !== JSON.stringify([...(existing.event_subscriptions ?? [])].sort())
  )

  useEffect(() => {
    if (!existing || initialised) return
    setName(existing.name)
    setDesc(existing.description ?? '')
    setSysPrompt(existing.system_prompt ?? '')
    setTriggerMsg(existing.trigger_message ?? '')
    setProvider(existing.provider ?? '')
    setModel(existing.model ?? '')
    setProjectId(existing.project_id ?? activeProjectId ?? '')
    setKind(existing.kind === 'supervisor' ? 'supervisor' : 'standard')
    setMode(existing.execution_mode ?? 'agent')
    setScriptName(existing.script_name ?? '')
    setMaxSteps(existing.max_steps ?? 5)
    setIntervalMode(existing.schedule_cron ? 'clock' : existing.run_interval_seconds ? 'interval' : 'manual')
    setCron(existing.schedule_cron ?? '')
    setCronTz(existing.schedule_timezone ?? '')
    setIntervalSecs(existing.run_interval_seconds ?? 3600)
    setEnabled(existing.enabled ?? true)
    setSelectedTools(existing.tools ?? [])
    setSelectedEvents(existing.event_subscriptions ?? [])
    setRetryOnFailure(existing.retry_on_failure ?? true)
    setMaxRetries(existing.max_retries ?? 3)
    setRetryDelaySecs(existing.retry_delay_seconds ?? 300)
    setInitialised(true)
  }, [existing, initialised, activeProjectId])

  // Providers + live models
  const { data: providers = [], isLoading: provsLoading } = useQuery<ProviderListItem[]>({
    queryKey: ['providers'],
    queryFn:  providersApi.list,
    staleTime: 30_000,
  })
  const [liveModels,    setLiveModels]    = useState<LiveModelOut[]>([])
  const [modelsLoading, setModelsLoading] = useState(false)
  useEffect(() => {
    // the model is not cleared here: on a daemon opened from cached data this ran after the fields were filled and blanked it
    // (choosing another provider clears it in the field's own handler)
    if (!provider) { setLiveModels([]); return }
    let cancelled = false
    setModelsLoading(true)
    providersApi.getModels(provider)
      .then(d  => { if (!cancelled) { setLiveModels(d.models); setModelsLoading(false) } })
      .catch(() => { if (!cancelled) { setLiveModels([]);      setModelsLoading(false) } })
    return () => { cancelled = true }
  }, [provider])

  const { data: allTools = [] } = useQuery<Tool[]>({
    queryKey: ['tools-all'],
    queryFn:  toolsApi.listAll,
    staleTime: 60_000,
  })

  const { data: projects = [] } = useQuery({
    queryKey: ['projects'],
    queryFn:  projectsApi.list,
    staleTime: 60_000,
  })

  // Derive project pause state from the linked project's actual status.
  // The daemon's lifecycle_status may still be 'permanently_failed' even when its
  // project is paused — so we cannot rely on lifecycle_status alone.
  const linkedProject   = (projects as import('@/api/projects').Project[]).find(p => p.id === projectId)
  const projectIsPaused = linkedProject?.status === 'paused' || linkedProject?.status === 'archived'

  const { mutate: submit, isPending: saving } = useMutation({
    mutationFn: () => {
      const payload: DaemonConfigRequest = {
        name:                 name.trim(),
        description:          description.trim()     || undefined,
        // the prompt, trigger, model and tools are not used in script mode (the server ignores them), so they are not sent
        system_prompt:        mode === 'script' ? undefined : systemPrompt.trim(),
        trigger_message:      mode === 'script' ? undefined : (triggerMessage.trim() || undefined),
        provider:             mode === 'script' ? undefined : (provider || undefined),
        model:                mode === 'script' ? undefined : (model.trim() || undefined),
        tools:                mode === 'script' ? undefined : (selectedTools.length > 0 ? selectedTools : undefined),
        // sent on EVERY save: the request is a full replace, so leaving it out puts a script daemon back to 'agent'
        execution_mode:       mode,
        script_name:          mode === 'script' ? scriptName : undefined,
        // 'system' is server-reserved — never send kind at all when editing
        // one, rather than relying solely on the backend's own strip-on-save
        // guard for it.
        kind:                 existing?.kind === 'system' ? undefined : kind,
        max_steps:            mode === 'script' ? undefined : maxSteps,
        // a daemon has an interval or clock times, never both (sending both is refused): the other is sent as null
        run_interval_seconds: intervalMode === 'interval' ? intervalSeconds : null,
        schedule_cron:        intervalMode === 'clock' ? cron.trim() : null,
        schedule_timezone:    intervalMode === 'clock' ? (cronTz.trim() || null) : null,
        enabled,
        retry_on_failure:     retryOnFailure,
        max_retries:          retryOnFailure ? maxRetries      : undefined,
        retry_delay_seconds:  retryOnFailure ? retryDelaySecs  : undefined,
        event_subscriptions:  selectedEvents.length > 0 ? selectedEvents : null,
        project_id:           projectId || undefined,
      }
      return isEdit ? daemonsApi.update(daemonName!, payload) : daemonsApi.create(payload)
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['daemons'] }); onSaved() },
    onError: (err: unknown) => {
      const e = err as { status?: number; detail?: unknown }
      // Section 101 - show the server's own sentence on the control it names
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
      } else if (e.status === 422 && typeof e.detail === 'string') {
        // P-05a: the script is not saved, or its file no longer matches what was saved: the server says why
        setFieldErrors({ script_name: e.detail })
      } else if (e.status === 403) {
        setServerError('Project is paused — resume the project to enable or disable this daemon.')
      } else {
        setServerError(e.status === 404 ? 'Daemon no longer exists.' : 'Save failed. Please try again.')
      }
    },
  })

  const { mutate: remove, isPending: removing } = useMutation({
    mutationFn: () => daemonsApi.remove(daemonName!),
    onSuccess:  () => { qc.invalidateQueries({ queryKey: ['daemons'] }); onBack() },
    onError:    () => setServerError('Delete failed.'),
  })

  const { mutate: pauseDaemon } = useMutation({
    mutationFn: () => daemonsApi.pause(daemonName!),
    onSuccess:  () => qc.invalidateQueries({ queryKey: ['daemon', daemonName] }),
  })
  const { mutate: resumeDaemon } = useMutation({
    mutationFn: () => daemonsApi.resume(daemonName!),
    onSuccess:  () => qc.invalidateQueries({ queryKey: ['daemon', daemonName] }),
  })
  const { mutate: resetFailures } = useMutation({
    mutationFn: () => daemonsApi.resetFailures(daemonName!),
    onSuccess:  () => qc.invalidateQueries({ queryKey: ['daemon', daemonName] }),
  })

  const handleTrigger = async () => {
    if (triggerState === 'loading' || !daemonName) return
    setTriggerState('loading')
    try {
      const outcome = await daemonTrigger.trigger(daemonName)
      if (outcome.kind === 'declined') { setTriggerState('idle'); return }
      setOkLabel(outcome.kind === 'started' ? 'Triggered!' : outcome.kind === 'queued' ? 'Queued' : 'Already waiting')
      setTriggerState('ok')
      setTimeout(() => setTriggerState('idle'), 3000)
    } catch (err: unknown) {
      const e = err as { status?: number }
      setTriggerState('error')
      setTimeout(() => setTriggerState('idle'), 3000)
      if (e.status === 403) {
        setServerError('Cannot trigger — project is paused. Resume the project first.')
      }
    }
  }

  const handleSubmit = () => {
    const errs: Record<string, string> = {}
    if (!name.trim()) errs.name = 'Name is required'
    else if (!/^[a-z0-9_-]+$/.test(name.trim())) errs.name = 'Lowercase letters, numbers, hyphens, underscores only'
    if (mode === 'script') { if (!scriptName) errs.script_name = 'Choose the script this daemon runs' }
    else {
      if (!systemPrompt.trim()) errs.system_prompt = 'System prompt is required'
      if (maxSteps < 1 || maxSteps > 50) errs.max_steps = 'Must be 1–50'
    }
    if (intervalMode === 'interval' && intervalSeconds < 60) errs.run_interval_seconds = 'Minimum interval is 60 seconds'
    if (intervalMode === 'clock' && !cron.trim()) errs.schedule_cron = 'Choose when it runs'
    else if (intervalMode === 'clock' && cronProblem) errs.schedule_cron = cronProblem
    if (retryOnFailure && retryDelaySecs < 60) errs.retry_delay_seconds = 'Minimum retry delay is 60 seconds'
    // Section 101 - a provider override needs a model (see AgentEditView)
    if (mode === 'agent' && provider && !model.trim()) errs.model = 'A provider override needs a model too. Pick a model, or clear the provider to inherit from the session.'
    if (Object.keys(errs).length > 0) {
      setFieldErrors(errs)
      // The system prompt field is collapsed to read-only behind an edit
      // icon by default — force it open so the required-field error is
      // actually visible next to an editable input, not just a stray line
      // of red text under a locked field.
      if (errs.system_prompt) { setDaemonPromptSnapshot(systemPrompt); setEditingDaemonPrompt(true) }
      return
    }
    setFieldErrors({})
    setProviderReason(null)
    setServerError(null)
    submit()
  }

  const toggleTool  = (t: string) => setSelectedTools(p => p.includes(t) ? p.filter(x => x !== t) : [...p, t])
  const toggleEvent = (ev: string) => setSelectedEvents(p => p.includes(ev) ? p.filter(x => x !== ev) : [...p, ev])

  const PRESETS = [
    { label: '1h',  secs: 3_600   },
    { label: '6h',  secs: 21_600  },
    { label: '12h', secs: 43_200  },
    { label: '24h', secs: 86_400  },
    { label: '7d',  secs: 604_800 },
  ]

  const AVAILABLE_EVENTS = [
    { key: 'execution.completed', label: 'execution.completed — trigger when any execution completes' },
    { key: 'execution.failed',    label: 'execution.failed — trigger when any execution fails' },
  ]

  const ls = existing?.lifecycle_status

  if (isEdit && loadingDaemon && !initialised) {
    return (
      <div className="detail">
        <div className="detail-body" style={{ display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
          <Loader2 size={20} className="u-spin" style={{ color: 'var(--text-3)' }} />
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
          <ChevronRight size={11} style={{ transform: 'rotate(180deg)' }} /> Daemons
        </button>
        <div className="dh-icon" style={{ background: 'color-mix(in srgb, var(--accent) 10%, transparent)', borderColor: 'color-mix(in srgb, var(--accent) 25%, transparent)', color: 'var(--accent)' }}>
          <Clock size={20} />
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <h2 className="dh-title">{isEdit ? name || daemonName! : 'New Daemon'}</h2>
            {isEdit && existing?.lifecycle_status && (
              <DaemonLifecycleBadge status={existing.lifecycle_status} />
            )}
            {isEdit && !!existing?.queued_runs && <Badge>{existing.queued_runs} waiting</Badge>}
          </div>
          <p className="dh-sub">
            {isEdit
              ? `${existing ? scheduleLabel(existing) : formatInterval(null)}${mode === 'script' ? ' · runs a saved script' : ` · max ${maxSteps} steps`}`
              : 'Configure a new daemon agent'}
          </p>
        </div>
        <div className="detail-actions">
          {isEdit && (
            (projectIsPaused || ls === 'project_paused') ? (
              <span
                title="Cannot trigger — project is paused. Resume the project first."
                style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 'var(--fs-xs)', color: 'var(--warn)', opacity: 0.6, cursor: 'not-allowed', padding: '5px 10px', borderRadius: 'var(--r-ctl)', border: '1px solid color-mix(in srgb, var(--warn) 25%, transparent)', background: 'color-mix(in srgb, var(--warn) 6%, transparent)' }}
              >
                <Play size={12} /> Run now
              </span>
            ) : (
              <button
                className="btn ghost"
                onClick={handleTrigger}
                disabled={triggerState === 'loading'}
                title="Trigger now"
                style={{ color: triggerState === 'ok' ? 'var(--ok)' : triggerState === 'error' ? 'var(--bad)' : undefined }}
              >
                {triggerState === 'loading' ? <Loader2 size={12} className="u-spin" />
                 : triggerState === 'ok'    ? <Check size={12} />
                 : triggerState === 'error' ? <AlertTriangle size={12} />
                 : <Play size={12} />}
                {triggerState === 'loading' ? 'Triggering…' : triggerState === 'ok' ? okLabel : triggerState === 'error' ? 'Failed' : 'Run now'}
              </button>
            )
          )}
          {(!isEdit || isDirty) && (
            <button className="btn primary" onClick={handleSubmit} disabled={saving}>
              {saving ? <Loader2 size={12} className="u-spin" /> : <Check size={12} />}
              {saving ? 'Saving…' : isEdit ? 'Save' : 'Create Daemon'}
            </button>
          )}
          {isEdit && (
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
          {daemonTrigger.dialog}
          {/* Delete: says that the run history goes too, and offers Pause instead */}
          {isEdit && daemonName && (
            <DeleteDaemonDialog open={deleteConfirm} name={daemonName} paused={ls === 'paused'} deleting={removing}
              onDelete={() => remove()} onClose={() => setDeleteConfirm(false)} />
          )}
        </div>
      </div>

      {/* Server error — rendered OUTSIDE the scrollable body so it's always visible */}
      {serverError && (
        <div className="flex items-center gap-2 px-4 py-2.5 text-xs"
          style={{ background: 'color-mix(in srgb, var(--warn) 9%, transparent)', borderBottom: '1px solid color-mix(in srgb, var(--warn) 25%, transparent)', color: 'var(--warn)', flexShrink: 0 }}>
          <AlertTriangle size={12} style={{ flexShrink: 0 }} />
          <span style={{ flex: 1 }}>{serverError}</span>
          <button onClick={() => setServerError(null)} style={{ color: 'var(--text-3)', background: 'none', border: 'none', cursor: 'pointer', display: 'flex', padding: 0 }}>
            <X size={12} />
          </button>
        </div>
      )}

      <div className="detail-body" style={{ maxWidth: 'none' }}>
        {/* Tabs (edit only) */}
        {isEdit && (
          <div style={{ display: 'flex', borderBottom: '1px solid var(--border)', marginBottom: 20 }}>
            {(['config', 'history'] as const).map(tab => (
              <button
                key={tab}
                onClick={() => setActiveTab(tab)}
                style={{
                  display:        'flex',
                  alignItems:     'center',
                  gap:            6,
                  padding:        '10px 16px',
                  fontSize:       12,
                  fontWeight:     500,
                  color:          activeTab === tab ? 'var(--accent)' : 'var(--text-3)',
                  background:     'none',
                  border:         'none',
                  borderBottom:   activeTab === tab ? '2px solid var(--accent)' : '2px solid transparent',
                  marginBottom:   -1,
                  cursor:         'pointer',
                  transition:     'color 0.15s',
                  whiteSpace:     'nowrap',
                }}
              >
                {tab === 'config' ? <Zap size={11} /> : <History size={11} />}
                {tab === 'config' ? 'Config' : 'Run History'}
              </button>
            ))}
          </div>
        )}

        {/* Run history tab */}
        {isEdit && activeTab === 'history' && daemonName && (
          <DaemonRunHistoryTab daemonName={daemonName} lifecycleStatus={ls} queuedRuns={existing?.queued_runs ?? 0} />
        )}

        {/* Config tab (or create form) */}
        {(activeTab === 'config' || !isEdit) && (
          <>

            {/* Lifecycle status section (edit only) */}
            {isEdit && ls && (
              <div className="form-section">
                <h3>Lifecycle Status</h3>

                {/* Action buttons */}
                <div className="flex flex-wrap gap-2">
                  {ls === 'paused' && (
                    <button
                      onClick={() => resumeDaemon()}
                      className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium"
                      style={{ background: 'color-mix(in srgb, var(--ok) 10%, transparent)', border: '1px solid color-mix(in srgb, var(--ok) 25%, transparent)', color: 'var(--ok)' }}
                    ><Pause size={10} /> Resume</button>
                  )}
                  {(ls === 'idle' || ls === 'retrying') && isScheduled(existing) && (
                    <button
                      onClick={() => pauseDaemon()}
                      className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium"
                      style={{ background: 'color-mix(in srgb, var(--warn) 10%, transparent)', border: '1px solid color-mix(in srgb, var(--warn) 25%, transparent)', color: 'var(--warn)' }}
                    ><Pause size={10} /> Pause</button>
                  )}
                  {ls === 'permanently_failed' && (
                    <button
                      onClick={() => resetFailures()}
                      className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium"
                      style={{ background: 'color-mix(in srgb, var(--bad) 10%, transparent)', border: '1px solid color-mix(in srgb, var(--bad) 25%, transparent)', color: 'var(--bad)' }}
                    ><RotateCcw size={10} /> Reset Failures</button>
                  )}
                </div>

                {/* Permanently failed info */}
                {ls === 'permanently_failed' && (
                  <div className="flex flex-col gap-1 px-3 py-2 rounded-lg text-xs"
                    style={{ background: 'color-mix(in srgb, var(--bad) 7%, transparent)', border: '1px solid color-mix(in srgb, var(--bad) 20%, transparent)' }}>
                    <div className="flex items-center gap-1.5" style={{ color: 'var(--bad)' }}>
                      <AlertTriangle size={10} />
                      <span className="font-semibold">Permanently failed after {existing?.failure_count ?? 0} attempts</span>
                    </div>
                    {existing?.last_error && (
                      <p style={{ color: 'var(--text-2)', fontFamily: 'var(--font-mono)' }}>{existing.last_error}</p>
                    )}
                    {existing?.last_failure_at && (
                      <p style={{ color: 'var(--text-3)' }}>Failed at: {formatDate(serverTime(existing.last_failure_at).toISOString())}</p>
                    )}
                  </div>
                )}

                {/* Retrying info */}
                {ls === 'retrying' && (
                  <div className="flex flex-col gap-1 px-3 py-2 rounded-lg text-xs"
                    style={{ background: 'color-mix(in srgb, var(--warn) 7%, transparent)', border: '1px solid color-mix(in srgb, var(--warn) 20%, transparent)' }}>
                    <div className="flex items-center gap-1.5" style={{ color: 'var(--warn)' }}>
                      <RefreshCw size={10} />
                      <span className="font-semibold">Retrying ({existing?.failure_count ?? 0} of {existing?.max_retries ?? 3} attempts)</span>
                    </div>
                    <p style={{ color: 'var(--text-3)' }}>Next retry: {formatRelativeTime(existing?.next_run_at)}</p>
                  </div>
                )}

                {/* Running info */}
                {ls === 'running' && existing?.current_execution_id && (
                  <div className="flex items-center gap-2 px-3 py-2 rounded-lg text-xs"
                    style={{ background: 'color-mix(in srgb, var(--accent) 7%, transparent)', border: '1px solid color-mix(in srgb, var(--accent) 20%, transparent)' }}>
                    <Loader2 size={10} className="u-spin" style={{ color: 'var(--accent)' }} />
                    <span style={{ color: 'var(--text-2)' }}>Currently running —</span>
                    <span className="font-mono" style={{ color: 'var(--accent)' }}>{existing.current_execution_id}</span>
                  </div>
                )}

                {/* Timing */}
                <div className="flex flex-col gap-1">
                  <div className="flex items-center justify-between text-xs">
                    <span style={{ color: 'var(--text-3)' }}>Last run</span>
                    <span style={{ color: 'var(--text-2)' }}>{existing?.last_run_at ? formatDate(serverTime(existing.last_run_at).toISOString()) : 'Never'}</span>
                  </div>
                  {isScheduled(existing) && (
                    <div className="flex items-center justify-between text-xs">
                      <span style={{ color: 'var(--text-3)' }}>Next run</span>
                      <span style={{ color: 'var(--accent)' }}>{formatRelativeTime(existing?.next_run_at)}</span>
                    </div>
                  )}
                  {!!existing?.last_run_late_seconds && (
                    <p className="text-xs" style={{ color: 'var(--warn)' }}>
                      The last run started {lateText(existing.last_run_late_seconds)} after its time: EVA was not running then.
                    </p>
                  )}
                  {(existing?.recent_skips ?? []).slice(-3).reverse().map(s => (
                    <p key={`${s.at}-${s.slot}`} className="text-xs" style={{ color: 'var(--text-3)' }}>
                      Skipped {skipSlot(s.slot, existing?.schedule_timezone)}: {skipReason(s.reason)}.
                    </p>
                  ))}
                </div>
              </div>
            )}

            {/* Name */}
            <div className="form-section">
              <h3>Identity</h3>
              <div className="form-row">
                <label className="form-label">Name *</label>
                <input
                  type="text"
                  className="form-input"
                  value={name}
                  onChange={e => setName(e.target.value)}
                  disabled={isEdit}
                  placeholder="daily-reporter"
                  style={{
                    fontFamily: 'var(--font-mono)',
                    background: isEdit ? 'var(--surface-3)' : undefined,
                    color:      isEdit ? 'var(--text-3)' : undefined,
                    borderColor: fieldErrors.name ? 'color-mix(in srgb, var(--bad) 40%, transparent)' : undefined,
                  }}
                />
                {isEdit && <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', marginTop: 2 }}>Name cannot be changed after creation.</p>}
                {fieldErrors.name && <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--bad)', marginTop: 2 }}>{fieldErrors.name}</p>}
              </div>
              <div className="form-row">
                <label className="form-label">Kind</label>
                {existing?.kind === 'system' ? (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                    <span style={{
                      fontSize: 'var(--fs-xs)', fontWeight: 600, padding: '3px 9px', borderRadius: '999px',
                      background: 'color-mix(in srgb, var(--text) 6%, transparent)', color: 'var(--text-3)', border: '1px solid var(--border)',
                    }}>
                      system (reserved)
                    </span>
                    <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>Auto-created and managed by EVA — kind cannot be changed.</span>
                  </div>
                ) : (
                  <div style={{ display: 'flex', gap: 0, background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 'var(--r-ctl)', padding: 2, width: 'fit-content' }}>
                    {(['standard', 'supervisor'] as const).map(k => (
                      <button
                        key={k}
                        onClick={() => setKind(k)}
                        className="py-1.5 px-3 rounded-md text-xs font-medium transition-all duration-150"
                        style={{
                          background: kind === k ? 'var(--accent-bg)' : 'transparent',
                          border:     kind === k ? '1px solid var(--border)' : '1px solid transparent',
                          color:      kind === k ? 'var(--accent)' : 'var(--text-3)',
                        }}
                      >
                        {k === 'standard' ? 'Standard' : 'Supervisor (manages background processes)'}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <div className="form-row">
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 4 }}>
                  <span className="form-label" style={{ marginBottom: 0 }}>Description</span>
                  {!editingDesc ? (
                    <button className="icon-btn" style={{ width: 22, height: 22, padding: 0 }} title="Edit description"
                      onClick={() => { setDescSnapshot(description); setEditingDesc(true) }}>
                      <Edit3 size={11} />
                    </button>
                  ) : (
                    <div className="flex items-center gap-1.5">
                      <button className="btn ghost" style={{ fontSize: 'var(--fs-xs)', padding: '3px 9px' }}
                        onClick={() => { setDesc(descSnapshot); setEditingDesc(false) }}>Cancel</button>
                      <button className="btn primary" style={{ fontSize: 'var(--fs-xs)', padding: '3px 9px' }}
                        onClick={() => setEditingDesc(false)}>
                        <Check size={10} /> Save
                      </button>
                    </div>
                  )}
                </div>
                <textarea
                  className="form-input"
                  rows={2}
                  value={description}
                  onChange={e => setDesc(e.target.value)}
                  readOnly={!editingDesc}
                  placeholder="Brief description of what this daemon does…"
                  style={{
                    resize: editingDesc ? 'vertical' : 'none',
                    fontFamily: 'inherit',
                    borderColor: fieldErrors.description ? 'color-mix(in srgb, var(--bad) 40%, transparent)' : undefined,
                    opacity: editingDesc ? 1 : 0.85,
                    cursor: editingDesc ? 'text' : 'default',
                  }}
                />
              </div>
              <div className="form-row" style={{ marginBottom: 0 }}>
                <label className="form-label">Project (optional)</label>
                <select
                  className="form-input"
                  value={projectId}
                  onChange={e => setProjectId(e.target.value)}
                  style={{ color: projectId ? 'var(--text)' : 'var(--text-3)' }}
                >
                  <option value="">— no project —</option>
                  {(projects as Array<{ id: string; name: string }>).map(p => (
                    <option key={p.id} value={p.id}>{p.name}</option>
                  ))}
                </select>
              </div>
            </div>

            {/* P-05a: what the daemon does on a run: ask a model, or run a saved script */}
            <DaemonScriptSection mode={mode} onMode={m => { setMode(m); setFieldErrors({}) }} scriptName={scriptName} onScriptName={s => { setScriptName(s); setFieldErrors(f => ({ ...f, script_name: '' })) }} error={fieldErrors.script_name} />

            {/* System Prompt */}
            {mode === 'agent' && (
            <div className="form-section">
              <h3>Behaviour</h3>
              <div className="form-row">
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 6 }}>
                  <span className="form-label" style={{ marginBottom: 0 }}>System Prompt *</span>
                  {!editingDaemonPrompt ? (
                    <button className="icon-btn" style={{ width: 22, height: 22, padding: 0 }} title="Edit system prompt"
                      onClick={() => { setDaemonPromptSnapshot(systemPrompt); setEditingDaemonPrompt(true) }}>
                      <Edit3 size={11} />
                    </button>
                  ) : (
                    <div className="flex items-center gap-1.5">
                      <button className="btn ghost" style={{ fontSize: 'var(--fs-xs)', padding: '3px 9px' }}
                        onClick={() => { setSysPrompt(daemonPromptSnapshot); setEditingDaemonPrompt(false) }}>Cancel</button>
                      <button className="btn primary" style={{ fontSize: 'var(--fs-xs)', padding: '3px 9px' }}
                        onClick={() => setEditingDaemonPrompt(false)}>
                        <Check size={10} /> Save
                      </button>
                    </div>
                  )}
                </div>
                <SystemPromptField
                  value={systemPrompt}
                  onChange={setSysPrompt}
                  context="agent"
                  rows={14}
                  showEnhance
                  readOnly={!editingDaemonPrompt}
                  placeholder="You are a background monitoring agent. When activated, check…"
                />
                {fieldErrors.system_prompt && <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--bad)', marginTop: 2 }}>{fieldErrors.system_prompt}</p>}
              </div>
              <div className="form-row" style={{ marginBottom: 0 }}>
                <label className="form-label">Trigger Message</label>
                <input
                  type="text"
                  className="form-input"
                  value={triggerMessage}
                  onChange={e => setTriggerMsg(e.target.value)}
                  placeholder="You have been activated. Begin your task."
                  style={{ borderColor: fieldErrors.trigger_message ? 'color-mix(in srgb, var(--bad) 40%, transparent)' : undefined }}
                />
                <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', marginTop: 2 }}>Message sent at the start of each run. Leave blank for default.</p>
              </div>
            </div>

            )}

            {/* Schedule */}
            <div className="form-section">
              <h3>Schedule</h3>
              <div className="form-row" style={{ marginBottom: 0 }}>
                <label className="form-label">Run mode</label>
                <div style={{ display: 'flex', gap: 0, background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 'var(--r-ctl)', padding: 2 }}>
                  {(['manual', 'interval', 'clock'] as const).map(mode => (
                    <button
                      key={mode}
                      onClick={() => { setIntervalMode(mode); if (mode === 'clock' && !cron.trim()) setCron('0 9 * * *') }}
                      className="flex-1 py-1.5 rounded-md text-xs font-medium transition-all duration-150"
                      style={{
                        background: intervalMode === mode ? 'var(--accent-bg)' : 'transparent',
                        border:     intervalMode === mode ? '1px solid var(--border)' : '1px solid transparent',
                        color:      intervalMode === mode ? 'var(--accent)' : 'var(--text-3)',
                      }}
                    >
                      {mode === 'manual' ? 'Manual only' : mode === 'interval' ? 'Every …' : 'At set times'}
                    </button>
                  ))}
                </div>

                {intervalMode === 'clock' && (
                  <>
                    <DaemonClockSchedule cron={cron} timezone={cronTz} onChange={(c, z) => { setCron(c); setCronTz(z) }} onProblem={setCronProblem} />
                    {fieldErrors.schedule_cron && <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--bad)' }}>{fieldErrors.schedule_cron}</p>}
                  </>
                )}

                {intervalMode === 'interval' && (
                  <div className="flex flex-col gap-2 mt-2">
                    <div className="flex flex-wrap gap-1.5">
                      {PRESETS.map(p => (
                        <button
                          key={p.secs}
                          onClick={() => setIntervalSecs(p.secs)}
                          className="text-xs px-2.5 py-1 rounded-lg transition-colors"
                          style={{
                            background: intervalSeconds === p.secs ? 'var(--accent-bg)' : 'var(--surface-2)',
                            border:     `1px solid ${intervalSeconds === p.secs ? 'var(--border)' : 'var(--border)'}`,
                            color:      intervalSeconds === p.secs ? 'var(--accent)' : 'var(--text-3)',
                          }}
                        >{p.label}</button>
                      ))}
                    </div>
                    <div className="flex items-center gap-2">
                      <input
                        type="number"
                        min={60}
                        value={intervalSeconds}
                        onChange={e => setIntervalSecs(Math.max(60, Number(e.target.value)))}
                        className="form-input"
                        style={{ width: 100, fontFamily: 'var(--font-mono)', borderColor: fieldErrors.run_interval_seconds ? 'color-mix(in srgb, var(--bad) 40%, transparent)' : undefined }}
                      />
                      <span className="text-xs" style={{ color: 'var(--text-3)' }}>seconds (min 60) — currently: {formatInterval(intervalSeconds)}</span>
                    </div>
                    {fieldErrors.run_interval_seconds && <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--bad)' }}>{fieldErrors.run_interval_seconds}</p>}
                  </div>
                )}
              </div>
            </div>

            {/* Provider + Model */}
            {mode === 'agent' && (
            <div className="form-section">
              <h3>Model</h3>
              <div className="form-row">
                <label className="form-label">Provider</label>
                <SearchableSelect
                  value={provider}
                  onChange={v => { setProvider(v); setModel(''); setFieldErrors(f => ({ ...f, provider: '', model: '' })); setProviderReason(null) }}
                  options={[
                    { value: '', label: '— inherit from session —' },
                    ...chatReadyProviderOptions(providers as ProviderListItem[], provider),
                  ]}
                  placeholder={provsLoading ? '— loading…' : '— inherit from session —'}
                  loading={provsLoading}
                />
                {fieldErrors.provider && <ProviderFieldError message={fieldErrors.provider} reason={providerReason} />}
              </div>
              <div className="form-row">
                <label className="form-label">Model</label>
                {provider ? (
                  <SearchableSelect
                    value={model}
                    onChange={v => { setModel(v); setFieldErrors(f => ({ ...f, model: '' })) }}
                    options={modelOptions(liveModels, model, !modelsLoading)}
                    placeholder={modelsLoading ? '— loading models…' : '— select model —'}
                    loading={modelsLoading}
                  />
                ) : (
                  <SearchableSelect value="" onChange={() => {}} options={[{ value: '', label: '— inherit from session —' }]} placeholder="— inherit from session —" disabled />
                )}
                {fieldErrors.model && <ProviderFieldError message={fieldErrors.model} />}
              </div>
              <div className="form-row" style={{ marginBottom: 0 }}>
                <label className="form-label">Max Steps: {maxSteps}</label>
                <input
                  type="range" min={1} max={50} value={maxSteps}
                  onChange={e => setMaxSteps(Number(e.target.value))}
                  className="w-full accent-[var(--accent)]"
                />
                <div className="flex justify-between text-xs" style={{ color: 'var(--text-3)' }}>
                  <span>1</span><span>50</span>
                </div>
                {fieldErrors.max_steps && <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--bad)' }}>{fieldErrors.max_steps}</p>}
              </div>
            </div>

            )}

            {/* Event Subscriptions */}
            <div className="form-section">
              <button
                className="flex items-center gap-1.5 w-full text-left"
                style={{ background: 'none', border: 'none', cursor: 'pointer', padding: 0, fontSize: 'var(--fs-xs)', fontWeight: 600, letterSpacing: '0.06em', textTransform: 'uppercase', color: 'var(--text-3)' }}
                onClick={() => setEventsOpen(o => !o)}
              >
                {eventsOpen ? <ChevronDown size={10} style={{ color: 'var(--text-3)' }} /> : <ChevronRight size={10} style={{ color: 'var(--text-3)' }} />}
                Event Triggers {selectedEvents.length > 0 && <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--accent)', background: 'color-mix(in srgb, var(--accent) 10%, transparent)', padding: '0 5px', borderRadius: '999px' }}>{selectedEvents.length}</span>}
              </button>
              {eventsOpen && (
                <div className="rounded-lg p-2" style={{ background: 'var(--surface-2)', border: '1px solid var(--border)' }}>
                  {AVAILABLE_EVENTS.map(ev => (
                    <label
                      key={ev.key}
                      className="flex items-start gap-2 px-2 py-1.5 rounded-md cursor-pointer text-xs"
                      style={{ background: selectedEvents.includes(ev.key) ? 'color-mix(in srgb, var(--neural) 7%, transparent)' : 'transparent' }}
                    >
                      <input
                        type="checkbox"
                        checked={selectedEvents.includes(ev.key)}
                        onChange={() => toggleEvent(ev.key)}
                        className="mt-0.5 accent-[var(--neural)]"
                      />
                      <span style={{ color: 'var(--text)', lineHeight: '1.4' }}>{ev.label}</span>
                    </label>
                  ))}
                </div>
              )}
            </div>

            {/* Tool Whitelist */}
            {mode === 'agent' && (
            <div className="form-section">
              <button
                className="flex items-center gap-1.5 w-full text-left"
                style={{ background: 'none', border: 'none', cursor: 'pointer', padding: 0, fontSize: 'var(--fs-xs)', fontWeight: 600, letterSpacing: '0.06em', textTransform: 'uppercase', color: 'var(--text-3)' }}
                onClick={() => setToolsOpen(o => !o)}
              >
                {toolsOpen ? <ChevronDown size={10} style={{ color: 'var(--text-3)' }} /> : <ChevronRight size={10} style={{ color: 'var(--text-3)' }} />}
                Tool Whitelist {selectedTools.length > 0 && <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--accent)', background: 'color-mix(in srgb, var(--accent) 10%, transparent)', padding: '0 5px', borderRadius: '999px' }}>{selectedTools.length} selected</span>}
              </button>
              {!toolsOpen && (
                <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>
                  {selectedTools.length === 0 ? 'All tools available (no restriction)' : selectedTools.join(', ')}
                </p>
              )}
              {toolsOpen && (
                <div className="flex flex-col gap-0.5 max-h-48 overflow-y-auto rounded-lg p-2"
                  style={{ background: 'var(--surface-2)', border: '1px solid var(--border)' }}>
                  {(allTools as Tool[]).length === 0 && (
                    <p className="text-xs" style={{ color: 'var(--text-3)' }}>No tools available</p>
                  )}
                  {(allTools as Tool[]).map(t => (
                    <label
                      key={t.name}
                      className="flex items-center gap-2 px-2 py-1.5 rounded-md cursor-pointer"
                      style={{ background: selectedTools.includes(t.name) ? 'color-mix(in srgb, var(--accent) 6%, transparent)' : 'transparent' }}
                    >
                      <input type="checkbox" checked={selectedTools.includes(t.name)} onChange={() => toggleTool(t.name)} className="accent-[var(--accent)]" />
                      <span className="text-xs font-mono flex-1 truncate" style={{ color: 'var(--text)' }}>{t.name}</span>
                    </label>
                  ))}
                </div>
              )}
            </div>

            )}

            {/* Retry Settings */}
            <div className="form-section">
              <button
                className="flex items-center gap-1.5 w-full text-left"
                style={{ background: 'none', border: 'none', cursor: 'pointer', padding: 0, fontSize: 'var(--fs-xs)', fontWeight: 600, letterSpacing: '0.06em', textTransform: 'uppercase', color: 'var(--text-3)' }}
                onClick={() => setRetryOpen(o => !o)}
              >
                {retryOpen ? <ChevronDown size={10} style={{ color: 'var(--text-3)' }} /> : <ChevronRight size={10} style={{ color: 'var(--text-3)' }} />}
                Retry Settings
              </button>
              {retryOpen && (
                <div className="flex flex-col gap-3">
                  <div className="flex items-center justify-between px-3 py-2 rounded-lg"
                    style={{ background: 'var(--surface-2)', border: '1px solid var(--border)' }}>
                    <span className="text-xs font-medium" style={{ color: 'var(--text)' }}>Retry on failure</span>
                    <DaemonToggle value={retryOnFailure} onChange={setRetryOnFailure} />
                  </div>
                  {retryOnFailure && (
                    <>
                      <div className="form-row">
                        <label className="form-label">Max Retries: {maxRetries}</label>
                        <input type="range" min={1} max={10} value={maxRetries} onChange={e => setMaxRetries(Number(e.target.value))} className="w-full accent-[var(--accent)]" />
                        <div className="flex justify-between text-xs" style={{ color: 'var(--text-3)' }}><span>1</span><span>10</span></div>
                      </div>
                      <div className="form-row" style={{ marginBottom: 0 }}>
                        <label className="form-label">Base Retry Delay (seconds): doubles each attempt</label>
                        <input
                          type="number" min={60} value={retryDelaySecs}
                          onChange={e => setRetryDelaySecs(Math.max(60, Number(e.target.value)))}
                          className="form-input" style={{ width: 110, fontFamily: 'var(--font-mono)', borderColor: fieldErrors.retry_delay_seconds ? 'color-mix(in srgb, var(--bad) 40%, transparent)' : undefined }}
                        />
                        {fieldErrors.retry_delay_seconds && <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--bad)' }}>{fieldErrors.retry_delay_seconds}</p>}
                      </div>
                    </>
                  )}
                </div>
              )}
            </div>

            {/* Enabled toggle */}
            <div className="form-section">
              <div className="flex items-center justify-between px-4 py-3 rounded-lg"
                style={{
                  background: projectIsPaused ? 'color-mix(in srgb, var(--warn) 4%, transparent)' : 'var(--surface-2)',
                  border: `1px solid ${projectIsPaused ? 'color-mix(in srgb, var(--warn) 25%, transparent)' : 'var(--border)'}`,
                }}>
                <div>
                  <div className="text-sm font-medium" style={{ color: 'var(--text)' }}>Enabled</div>
                  <div className="text-xs mt-0.5" style={{ color: projectIsPaused ? 'var(--warn)' : 'var(--text-3)' }}>
                    {projectIsPaused
                      ? `Project is ${linkedProject?.status} — resume the project to enable or disable this daemon.`
                      : enabled ? 'Daemon will run on schedule / when triggered' : 'Daemon is paused — will not run automatically'}
                  </div>
                </div>
                <div style={{ opacity: projectIsPaused ? 0.4 : 1, pointerEvents: projectIsPaused ? 'none' : 'auto' }}>
                  <DaemonToggle value={enabled} onChange={setEnabled} />
                </div>
              </div>
            </div>

            {/* Webhook section (edit only) */}
            {isEdit && daemonName && (
              <div className="form-section">
                <button
                  className="flex items-center gap-1.5 w-full text-left"
                  style={{ background: 'none', border: 'none', cursor: 'pointer', padding: 0, fontSize: 'var(--fs-xs)', fontWeight: 600, letterSpacing: '0.06em', textTransform: 'uppercase', color: 'var(--text-3)' }}
                  onClick={() => setWebhookOpen(o => !o)}
                >
                  {webhookOpen ? <ChevronDown size={10} style={{ color: 'var(--text-3)' }} /> : <ChevronRight size={10} style={{ color: 'var(--text-3)' }} />}
                  Webhook
                </button>
                {webhookOpen && <DaemonWebhookSection daemonName={daemonName} expanded={webhookOpen} />}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  )
}
