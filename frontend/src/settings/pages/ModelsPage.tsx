import { useCallback, useEffect, useRef, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, Cpu, Globe, HardDrive, Key, Loader2, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { providersApi } from '@/api/tools'
import { sessionApi } from '@/api/session'
import { useSessionStore } from '@/store/sessionStore'
import { extractErrorDetail, fallbackIndexFromField, parseProviderError, REASON_NOT_CONFIGURED } from '@/lib/errors'
import { chatReadyProviderOptions, modelOptions as buildModelOptions } from '@/lib/providers'
import type { FallbackEntry, LiveModelOut, ModelCapabilities, ProviderListItem } from '@/types/api'
import { Badge, Button, Combobox, IconButton, ReasoningPicker, SettingRow } from '@/ui'
import { BalanceDetail, CardBalance } from '../ProviderBalance'
import { useSettings } from '../settingsStore'
import { Page, Section } from '../Page'

const FALLBACK_CAP = 5
const VALIDATE_MS = 900

interface ProviderErrors { provider?: { message: string; reason?: string }; model?: string; fallback?: Record<number, string> }

/** The server's own sentence for a choice it refused, under the control it belongs to. A missing key links to Settings > API keys with the provider chosen. */
function FieldError({ message, reason, provider }: { message: string; reason?: string | null; provider?: string }) {
  const openSettings = useSettings(s => s.openSettings)
  return (
    <p style={{ color: 'var(--bad)', fontSize: 'var(--fs-sm)', margin: '6px 0 0' }} role="alert">
      {message}
      {reason === REASON_NOT_CONFIGURED && <> <button type="button" className="u-link" onClick={() => openSettings('keys', { keyProvider: provider ?? null })}>Add a key</button></>}
    </p>
  )
}

/** What a model can do: the badges (reasoning, tools, vision…) and its context size. Shown under the default model and beside each fallback. */
function Caps({ caps, loading, compact }: { caps: ModelCapabilities | undefined; loading: boolean; compact?: boolean }) {
  if (loading) return <span className="u-faint u-row" style={{ fontSize: 'var(--fs-xs)' }}><Loader2 size={12} className="u-spin" /> Loading capabilities…</span>
  if (!caps) return null
  const list = ([
    [caps.supports_tool_calls, 'Tool Calls'], [caps.supports_reasoning, 'Reasoning'], [caps.supports_vision, 'Vision'],
    [caps.supports_streaming, 'Streaming'], [caps.supports_json_schema, 'JSON Schema'], [caps.supports_file_upload, 'File Upload'],
  ] as [boolean | null, string][]).filter(([v]) => v !== null)
  const sizes = [caps.max_context_tokens && `${(caps.max_context_tokens / 1000).toFixed(0)}K context`, caps.max_output_tokens && `${(caps.max_output_tokens / 1000).toFixed(0)}K output`].filter(Boolean).join(' · ')
  return (
    <div className={compact ? 'u-fbcaps' : 'u-capline'}>
      {list.map(([active, label]) => <Badge key={label} tone={active ? 'accent' : undefined}>{active ? '✓' : '✗'} {label}</Badge>)}
      {sizes && <span className="u-faint" style={{ fontSize: 'var(--fs-xs)', alignSelf: 'center' }}>{sizes}{caps.source !== 'unknown' && ` · via ${caps.source}`}</span>}
    </div>
  )
}

/** Settings > Models and providers: which providers are ready, the default provider and model (with what the model can do), and the fallback chain. */
export default function ModelsPage() {
  const config = useSessionStore(s => s.config)
  const setConfig = useSessionStore(s => s.setConfig)
  const markClean = useSessionStore(s => s.markClean)
  const openSettings = useSettings(s => s.openSettings)

  const { data: providers = [], isLoading: providersLoading, isError: providersError, refetch: refetchProviders } = useQuery<ProviderListItem[]>({
    queryKey: ['providers'], queryFn: providersApi.list, retry: 2, staleTime: 0, gcTime: 0,
  })

  const [liveModels, setLiveModels] = useState<LiveModelOut[]>([])
  const [modelsLoading, setModelsLoading] = useState(false)
  const [modelsError, setModelsError] = useState<string | null>(null)
  const [keyNeeded, setKeyNeeded] = useState(false)
  const [errors, setErrors] = useState<ProviderErrors>({})
  const [warnings, setWarnings] = useState<string[]>([])
  const [saveError, setSaveError] = useState<string | null>(null)

  // Models of the chosen provider.
  useEffect(() => {
    if (!config.provider) { setLiveModels([]); setModelsError(null); setKeyNeeded(false); return }
    let cancelled = false
    setModelsLoading(true); setModelsError(null); setKeyNeeded(false)
    providersApi.getModels(config.provider)
      .then(d => { if (!cancelled) setLiveModels(d.models.filter(m => m.active)) })
      .catch((err: unknown) => {
        if (cancelled) return
        const detail = err != null && typeof err === 'object' && 'detail' in err ? (err as Record<string, unknown>).detail : undefined
        const code = detail != null && typeof detail === 'object' && 'code' in (detail as object) ? String((detail as Record<string, unknown>).code) : undefined
        const status = (err as { status?: number } | null)?.status
        if (code === 'EVA_KEY_NOT_CONFIGURED') setKeyNeeded(true)
        else if (status === 404) setModelsError("This provider isn't offered in EVA any more - choose another.")
        else setModelsError('Could not load models — check backend connectivity.')
        setLiveModels([])
      })
      .finally(() => { if (!cancelled) setModelsLoading(false) })
    return () => { cancelled = true }
  }, [config.provider])

  const { data: modelCaps, isLoading: capsLoading } = useQuery({
    queryKey: ['capabilities', config.provider, config.model],
    queryFn: () => providersApi.getCapabilities(config.provider!, config.model!),
    enabled: !!(config.provider && config.model),
    staleTime: 5 * 60_000,
  })

  // The primary picker offers chat-ready providers only; a saved choice that is no longer offered stays visible, flagged.
  const providerOptions = chatReadyProviderOptions(providers, providersLoading ? undefined : config.provider)
  const modelOptions = buildModelOptions(liveModels, config.model, !modelsLoading && !keyNeeded && !modelsError)
  const sorted = [...providers].sort((a, b) => (b.chat_ready ? 1 : 0) - (a.chat_ready ? 1 : 0))
  const readyCount = providers.filter(p => p.chat_ready).length
  const active = providers.find(p => p.provider === config.provider)
  const primaryUnavailable = !providersLoading && !providersError && !!config.provider && !active?.chat_ready

  // Saving with the server's verdict. The app-wide autosave also saves these fields but swallows refusals; this check shows the server's
  // sentence under the control it belongs to (provider, model or a fallback row), as the old Save button did.
  const { mutate: validate, isPending: validating } = useMutation({
    mutationFn: () => sessionApi.setSession(useSessionStore.getState().config),
    onSuccess: data => {
      if (data?.reasoning !== useSessionStore.getState().config.reasoning) setConfig({ reasoning: data?.reasoning ?? null })
      markClean()
      setErrors({}); setSaveError(null); setWarnings(data?.warnings ?? [])
    },
    onError: (err: unknown) => {
      setWarnings([])
      const problem = parseProviderError(err)
      if (problem) {
        const idx = fallbackIndexFromField(problem.field)
        setErrors(idx !== null ? { fallback: { [idx]: problem.message } } : problem.field === 'model' ? { model: problem.message } : { provider: { message: problem.message, reason: problem.reason } })
        setSaveError("Couldn't save — see the highlighted provider setting.")
        return
      }
      setErrors({})
      const generic = 'Failed to save preferences. Please try again.'
      const status = (err as { status?: number } | null)?.status
      setSaveError(status !== undefined && status < 500 ? extractErrorDetail(err, generic) : generic)
    },
  })

  const chainKey = JSON.stringify(config.fallback_chain ?? [])
  const choiceKey = `${config.provider ?? ''}|${config.model ?? ''}|${chainKey}`
  const lastKey = useRef(choiceKey)
  useEffect(() => {
    if (choiceKey === lastKey.current) return
    lastKey.current = choiceKey
    const t = setTimeout(() => validate(), VALIDATE_MS)
    return () => clearTimeout(t)
  }, [choiceKey, validate])

  const edited = useCallback(() => { setErrors({}); setSaveError(null) }, [])
  const chain: FallbackEntry[] = config.fallback_chain ?? []
  const firstReady = providers.find(p => p.chat_ready)?.provider
  const atCap = chain.length >= FALLBACK_CAP

  return (
    <Page title="Models and providers" lead="Which providers EVA can use, the model it starts with, and what it tries when that one fails." session>
      {/* ── providers ── */}
      <Section title="Configured providers" summary={`${readyCount} ready`}>
      {providersLoading ? (
        <div className="u-row u-faint" style={{ margin: '10px 0' }}><Loader2 size={14} className="u-spin" /> Loading providers…</div>
      ) : (
        <div className="u-pgrid" data-row="providers">
          {sorted.map(p => {
            const needsKey = !p.is_configured && !p.is_local
            const body = (
              <>
                <div className="u-nm">
                  {p.is_local ? <HardDrive size={14} style={{ color: 'var(--ok)' }} aria-hidden /> : <Cpu size={14} style={{ color: p.chat_ready ? 'var(--accent)' : 'var(--text-3)' }} aria-hidden />}
                  <span className="u-grow u-trunc">{p.display_name}</span>
                  {p.chat_ready ? <CheckCircle2 size={14} style={{ color: 'var(--ok)' }} aria-label="Ready" />
                    : p.is_local ? <Badge tone="ok">local</Badge>
                    : p.is_configured ? <span title="A key is saved, but this provider cannot be used for chat yet"><AlertTriangle size={14} style={{ color: 'var(--warn)' }} /></span>
                    : <Key size={14} style={{ color: 'var(--warn)' }} aria-hidden />}
                </div>
                <div className="u-meta">
                  {p.is_native && <Badge tone="accent">native</Badge>}
                  {p.is_local && <Badge tone="ok">local</Badge>}
                  {p.is_local && <Badge tone="ok">no cost</Badge>}
                  {!p.is_native && !p.is_local && <Badge>gateway</Badge>}
                  <Badge>{p.provider}</Badge>
                  {needsKey && <Badge tone="warn">API key needed</Badge>}
                </div>
                <CardBalance provider={p.provider} enabled={p.is_configured && !p.is_local} />
              </>
            )
            // A provider that needs a key is a button: it opens Settings > API keys with that provider already chosen.
            return needsKey
              ? <button key={p.provider} type="button" className="u-pcard u-key" onClick={() => openSettings('keys', { keyProvider: p.provider })}>{body}</button>
              : <div key={p.provider} className="u-pcard">{body}</div>
          })}
        </div>
      )}

      </Section>

      {/* ── default provider and model ── */}
      <Section title="Default provider and model">
      {providersError && <p style={{ color: 'var(--bad)' }}><AlertTriangle size={14} /> Failed to load providers.</p>}
      {primaryUnavailable && (
        <p style={{ color: 'var(--warn)' }}><AlertTriangle size={14} /> {active?.is_configured === false
          ? 'No key is saved for this provider - chat will fail. Add one under API Keys, or choose another provider.'
          : 'This provider cannot be used for chat - choose another.'}</p>
      )}

      <SettingRow rowId="default-provider" title="Provider" scope="New chats" help="The provider EVA uses unless a chat says otherwise."
        control={<>
          <IconButton label="Refresh providers" onClick={() => refetchProviders()} disabled={providersLoading}><RefreshCw size={14} className={providersLoading ? 'u-spin' : ''} /></IconButton>
          <Combobox label="Provider" value={config.provider ?? ''} onChange={v => { edited(); setConfig({ provider: v as never, model: '' }) }} options={providerOptions}
            placeholder={providersLoading ? 'loading providers…' : 'select provider'} loading={providersLoading} />
        </>}>
        {errors.provider && <div style={{ gridColumn: '1 / -1' }}><FieldError message={errors.provider.message} reason={errors.provider.reason} provider={config.provider ?? undefined} /></div>}
        {active && (
          <div className="u-capline" style={{ gridColumn: '1 / -1' }}>
            {active.is_local && <Badge tone="ok"><HardDrive size={12} /> Local · No API Cost</Badge>}
            {active.is_native && !active.is_local && <Badge tone="accent"><Globe size={12} /> Native provider</Badge>}
            {!active.is_configured && !active.is_local && <Badge tone="warn"><Key size={12} /> API key needed</Badge>}
            {active.is_configured && !active.chat_ready && <Badge tone="warn"><AlertTriangle size={12} /> Not available for chat</Badge>}
            {active.chat_ready && !active.is_local && <Badge tone="ok"><CheckCircle2 size={12} /> Configured</Badge>}
          </div>
        )}
        {active && <div style={{ gridColumn: '1 / -1' }}><BalanceDetail provider={active.provider} configured={active.is_configured} isLocal={active.is_local} /></div>}
      </SettingRow>

      <SettingRow rowId="default-model" title="Model" scope="New chats" help="What this model can do is shown right below it."
        control={<>
          {config.provider && (
            <IconButton label="Refresh models" onClick={async () => { if (modelsLoading) return; try { await providersApi.refreshModels(config.provider!) } catch { /* the list below keeps its last content */ } setLiveModels([]) }}>
              <RefreshCw size={14} className={modelsLoading ? 'u-spin' : ''} />
            </IconButton>
          )}
          <Combobox label="Model" value={config.model ?? ''} onChange={v => { edited(); setConfig({ model: v }) }} options={modelOptions}
            placeholder={modelsLoading ? 'loading models…' : 'select model'} loading={modelsLoading} disabled={!config.provider} />
        </>}>
        {keyNeeded && (
          <button type="button" className="u-pcard u-key u-key-banner" style={{ gridColumn: '1 / -1' }} onClick={() => openSettings('keys', { keyProvider: config.provider ?? null })}>
            <div className="u-nm"><Key size={14} style={{ color: 'var(--warn)' }} /> API key not configured</div>
            <div className="u-faint" style={{ fontSize: 'var(--fs-sm)' }}>Add your key in API Keys settings</div>
          </button>
        )}
        {modelsError && <div style={{ gridColumn: '1 / -1', color: 'var(--text-2)' }}><AlertTriangle size={14} /> {modelsError}</div>}
        {errors.model && <div style={{ gridColumn: '1 / -1' }}><FieldError message={errors.model} /></div>}
        {config.model && <div style={{ gridColumn: '1 / -1' }}><Caps caps={modelCaps} loading={capsLoading} /></div>}
      </SettingRow>

      {modelCaps?.supports_reasoning !== false && (
        <SettingRow rowId="default-reasoning" title="Reasoning level" scope="New chats" help="How much the model thinks before answering."
          control={<ReasoningPicker supports_reasoning={modelCaps?.supports_reasoning ?? true} levels={modelCaps?.reasoning_levels ?? null} canDisable={modelCaps?.reasoning_can_disable ?? null}
            value={config.reasoning} onChange={v => setConfig({ reasoning: v })} />} />
      )}

      </Section>

      {/* ── fallback chain ── */}
      <Section title="Fallback chain" summary={chain.length ? `${chain.length} of ${FALLBACK_CAP}` : 'none'}>
      <p className="u-help" style={{ margin: '4px 0 10px' }}>If the primary provider fails, EVA tries these in order.</p>
      <div data-row="fallback-chain" className="u-col" style={{ gap: 8 }}>
        {chain.length === 0 && <p className="u-faint" style={{ margin: 0, fontStyle: 'italic' }}>No fallbacks configured — EVA will only use the primary provider.</p>}
        {chain.map((e, i) => (
          <FallbackRow key={i} entry={e} index={i} providers={providers} error={errors.fallback?.[i]}
            onUpdate={p => { edited(); setConfig({ fallback_chain: chain.map((x, idx) => (idx === i ? { ...x, ...p } : x)) }) }}
            onRemove={() => { edited(); setConfig({ fallback_chain: chain.filter((_, idx) => idx !== i) }) }} />
        ))}
        <div className="u-row">
          <Button onClick={() => { if (!atCap && firstReady) { edited(); setConfig({ fallback_chain: [...chain, { provider: firstReady, model: '' }] }) } }}
            disabled={atCap || !firstReady} title={!firstReady ? 'Add an API key first — no provider is ready to chat' : undefined}><Plus size={14} /> Add Fallback</Button>
          {chain.length > 0 && <span className="u-faint" style={{ fontSize: 'var(--fs-xs)', color: atCap ? 'var(--warn)' : undefined }}>{atCap ? 'Max 5 reached' : `${chain.length} / ${FALLBACK_CAP}`}</span>}
        </div>
      </div>

      </Section>

      <div className="u-savebar" role="status" style={{ marginTop: 14 }}>
        {validating ? <><Loader2 size={14} className="u-spin" /> Checking…</> : saveError ? <span style={{ color: 'var(--bad)' }}>{saveError}</span> : warnings.length > 0 ? <span style={{ color: 'var(--warn)' }}>{warnings[0]}{warnings.length > 1 ? ` (+${warnings.length - 1} more)` : ''}</span> : null}
        <span className="u-grow" />
        <Button size="sm" onClick={() => validate()} disabled={validating}>Save now</Button>
      </div>
    </Page>
  )
}

function FallbackRow({ entry, index, providers, error, onUpdate, onRemove }: {
  entry: FallbackEntry; index: number; providers: ProviderListItem[]; error?: string
  onUpdate: (p: Partial<FallbackEntry>) => void; onRemove: () => void
}) {
  const [models, setModels] = useState<LiveModelOut[]>([])
  const [loading, setLoading] = useState(false)
  useEffect(() => {
    if (!entry.provider) { setModels([]); return }
    let cancelled = false
    setLoading(true)
    providersApi.getModels(entry.provider)
      .then(d => { if (!cancelled) { setModels(d.models.filter(m => m.active)); setLoading(false) } })
      .catch(() => { if (!cancelled) { setModels([]); setLoading(false) } })
    return () => { cancelled = true }
  }, [entry.provider])
  const { data: caps, isLoading: capsLoading } = useQuery({
    queryKey: ['capabilities', entry.provider, entry.model],
    queryFn: () => providersApi.getCapabilities(entry.provider, entry.model),
    enabled: !!(entry.provider && entry.model),
    staleTime: 5 * 60_000,
  })

  return (
    <div>
      <div className={`u-fbitem${error ? ' u-err' : ''}`}>
        <span className="u-faint" style={{ textAlign: 'center' }}>{index + 1}</span>
        <Combobox label={`Fallback ${index + 1} provider`} value={entry.provider} onChange={v => onUpdate({ provider: v as never, model: '' })} options={chatReadyProviderOptions(providers, entry.provider)} placeholder="provider" />
        <Combobox label={`Fallback ${index + 1} model`} value={entry.model} onChange={v => onUpdate({ model: v })} options={buildModelOptions(models, entry.model, !loading)} placeholder={loading ? 'loading…' : 'model'} loading={loading} disabled={!entry.provider} />
        {entry.model ? <Caps caps={caps} loading={capsLoading} compact /> : <span />}
        <IconButton label={`Remove fallback ${index + 1}`} onClick={onRemove}><Trash2 size={14} /></IconButton>
      </div>
      {error && <FieldError message={error} provider={entry.provider} />}
    </div>
  )
}
