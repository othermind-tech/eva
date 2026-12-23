import { useCallback, useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, Eye, EyeOff, Info, Key, Loader2, Server, Trash2, XCircle } from 'lucide-react'
import { providersApi } from '@/api/tools'
import { secretsApi } from '@/api/secrets'
import { extractErrorDetail } from '@/lib/errors'
import type { SecretDeleteResponse } from '@/types/api'
import { Badge, Button, Combobox, IconButton, Input, SettingRow, StatusDot } from '@/ui'
import { useSettings } from '../settingsStore'
import { Page, Section } from '../Page'

interface KeyProvider { id: string; label: string; configured: boolean }

/**
 * Settings > API keys: save, check and remove provider keys, and the address of local models (Ollama).
 * Opens with a provider already chosen when it was reached from an "API key needed" banner or card (useSettings.keyProvider).
 */
export default function KeysPage() {
  const queryClient = useQueryClient()
  const wanted = useSettings(s => s.keyProvider)
  const keyInput = useRef<HTMLInputElement>(null)

  const [providers, setProviders] = useState<KeyProvider[]>([])
  const [loaded, setLoaded] = useState(false)
  const [selectedId, setSelectedId] = useState('')
  const [keyValue, setKeyValue] = useState('')
  const [showKey, setShowKey] = useState(false)
  const [saving, setSaving] = useState(false)
  const [result, setResult] = useState<{ valid: boolean | null; message: string } | null>(null)
  const [error, setError] = useState<string | null>(null)
  // Removing a key deletes it from the computer's credential store, shared by every EVA account here, so the confirm step says so.
  const [confirmRemove, setConfirmRemove] = useState(false)
  const [removing, setRemoving] = useState(false)
  const [removeResult, setRemoveResult] = useState<SecretDeleteResponse | null>(null)
  const [removeError, setRemoveError] = useState<string | null>(null)

  // Re-read the list after a save or remove so the saved marker is truthful, and refresh the shared providers cache so every picker re-evaluates.
  const load = useCallback((keepSelection: boolean, prefer?: string | null) =>
    providersApi.list().then(list => {
      const cloud = list.filter(p => !p.is_local).map(p => ({ id: p.provider, label: p.display_name, configured: p.is_configured }))
      setProviders(cloud)
      setSelectedId(cur => (prefer && cloud.some(c => c.id === prefer) ? prefer : keepSelection && cur ? cur : cloud[0]?.id ?? ''))
      void queryClient.invalidateQueries({ queryKey: ['providers'] })
    }), [queryClient])

  useEffect(() => { load(false, wanted).catch(() => {}).finally(() => setLoaded(true)) }, [load, wanted])
  // Arriving from a banner: the key box is focused so the user can paste straight away.
  useEffect(() => { if (loaded && wanted) keyInput.current?.focus() }, [loaded, wanted])

  const choose = (id: string) => { setSelectedId(id); setKeyValue(''); setResult(null); setError(null); setShowKey(false); setConfirmRemove(false); setRemoveResult(null); setRemoveError(null) }
  const selected = providers.find(p => p.id === selectedId)
  const label = selected?.label ?? selectedId
  const configured = selected?.configured ?? false
  const canSave = !!keyValue.trim() && !saving && !!selectedId

  const saveKey = async () => {
    if (!keyValue.trim()) return
    setSaving(true); setResult(null); setError(null)
    try {
      const res = await secretsApi.setProviderKey(selectedId, keyValue.trim())
      setResult({ valid: res.valid, message: res.message }); setKeyValue(''); setRemoveResult(null); setRemoveError(null)
      void load(true).catch(() => {})
    } catch (err: unknown) { setError((err as { detail?: string })?.detail ?? 'Failed to save key.') }
    finally { setSaving(false) }
  }
  const removeKey = async () => {
    setRemoving(true); setRemoveError(null); setRemoveResult(null)
    try {
      const res = await secretsApi.deleteProviderKey(selectedId)
      setRemoveResult(res); setConfirmRemove(false); setResult(null)
      await load(true)
    } catch (err: unknown) {
      // 400 (unknown provider), 429 (rate limit), 503 (credential store unreachable: the key was NOT removed). The server's own sentence says which.
      setRemoveError(extractErrorDetail(err, 'Could not remove the key.')); setConfirmRemove(false)
    } finally { setRemoving(false) }
  }

  // Local models (Ollama): a host address instead of a key.
  const [baseUrl, setBaseUrl] = useState('')
  const [reachable, setReachable] = useState<boolean | null>(null)
  const [ollamaLoading, setOllamaLoading] = useState(true)
  const [ollamaSaving, setOllamaSaving] = useState(false)
  const [ollamaError, setOllamaError] = useState<string | null>(null)
  useEffect(() => {
    secretsApi.getOllamaBaseUrl().then(r => { setBaseUrl(r.base_url); setReachable(r.reachable) }).catch(() => setOllamaError('Failed to load Ollama settings.')).finally(() => setOllamaLoading(false))
  }, [])
  const saveOllama = async () => {
    if (!baseUrl.trim()) return
    setOllamaSaving(true); setOllamaError(null)
    try { const r = await secretsApi.setOllamaBaseUrl(baseUrl.trim()); setBaseUrl(r.base_url); setReachable(r.reachable) }
    catch (err: unknown) { setOllamaError((err as { detail?: string })?.detail ?? 'Failed to save.') }
    finally { setOllamaSaving(false) }
  }

  return (
    <Page title="API keys" lead="Configure provider keys and local model endpoints. Keys are write-only — there is no way to read a key back once saved.">
      <Section title="Provider keys" summary={selected ? (configured ? 'key saved' : 'no key') : undefined}>

      <SettingRow rowId="key-provider" title="Provider" help="Providers that already have a key saved are marked “key saved”."
        control={
          <Combobox label="Provider" value={selectedId} onChange={choose} loading={!loaded} placeholder={loaded ? 'Select provider' : 'Loading…'}
            options={providers.map(p => ({ value: p.id, label: p.label, meta: p.configured ? 'key saved' : undefined }))} />
        } />

      <SettingRow rowId="key-value" title="API Key" help="Keys take effect immediately — no restart required." block>
        <div className="u-row">
          <span className="u-auth-pw u-grow">
            <Input ref={keyInput} type={showKey ? 'text' : 'password'} value={keyValue} placeholder={`Paste ${label} key…`} autoComplete="off" spellCheck={false} style={{ width: '100%' }}
              onChange={e => { setKeyValue(e.target.value); setResult(null); setError(null) }} onKeyDown={e => e.key === 'Enter' && saveKey()} aria-label="API key" />
            <IconButton label={showKey ? 'Hide key' : 'Reveal key'} onClick={() => setShowKey(s => !s)}>{showKey ? <EyeOff size={14} /> : <Eye size={14} />}</IconButton>
          </span>
          <Button variant="primary" onClick={saveKey} disabled={!canSave} loading={saving}>{saving ? 'Saving…' : <><Key size={14} /> Save Key</>}</Button>
        </div>
        <div className="u-row" style={{ marginTop: 8, minHeight: 24 }}>
          {configured && <span className="u-row u-faint"><StatusDot tone="ok" /> A key is saved for {label}</span>}
          {result && (result.valid === true ? <Badge tone="ok"><CheckCircle2 size={12} /> Validated</Badge>
            : result.valid === false ? <Badge tone="bad"><AlertTriangle size={12} /> Key rejected</Badge>
            : <Badge><Info size={12} /> Saved</Badge>)}
          {error && <span className="u-row" style={{ color: 'var(--bad)' }} role="alert"><XCircle size={14} /> {error}</span>}
        </div>
        {result?.message && <p className="u-help" style={{ margin: '6px 0 0' }}>{result.message}</p>}
      </SettingRow>

      {configured && !confirmRemove && (
        <div style={{ padding: '4px 0 8px' }}><Button variant="danger" onClick={() => { setConfirmRemove(true); setRemoveResult(null); setRemoveError(null) }}><Trash2 size={14} /> Remove key</Button></div>
      )}
      {confirmRemove && (
        <div className="u-note-box" style={{ borderColor: 'color-mix(in srgb, var(--bad) 35%, transparent)' }} role="alertdialog" aria-label="Confirm removing the key">
          <div style={{ fontWeight: 600, color: 'var(--text)' }}>Remove the {label} key?</div>
          <p style={{ margin: '6px 0 10px' }}>
            This deletes the key from this computer's credential store, so it is removed for <strong>all EVA accounts</strong> on this machine. It does <strong>not</strong> revoke the key at {label} — if it was exposed, revoke it in your {label} account too.
          </p>
          <div className="u-row">
            <Button onClick={() => setConfirmRemove(false)} disabled={removing}>Cancel</Button>
            <Button variant="danger" onClick={removeKey} loading={removing}>{removing ? 'Removing…' : <><Trash2 size={14} /> Remove key</>}</Button>
          </div>
        </div>
      )}
      {removeError && <p className="u-row" style={{ color: 'var(--bad)' }} role="alert"><XCircle size={14} /> {removeError}</p>}
      {removeResult && (
        <div className="u-note-box" role="status" style={{ borderColor: removeResult.warnings.length ? 'color-mix(in srgb, var(--warn) 35%, transparent)' : 'color-mix(in srgb, var(--ok) 30%, transparent)' }}>
          <div style={{ fontWeight: 600, color: removeResult.deleted ? 'var(--ok)' : 'var(--text-2)' }}>{removeResult.deleted ? `${label} key removed` : `No ${label} key was stored`}</div>
          <div style={{ marginTop: 4 }}>{removeResult.message}</div>
          {removeResult.warnings.length > 0 && <ul style={{ margin: '6px 0 0', paddingLeft: 18 }}>{removeResult.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>}
          {removeResult.in_use.session_primary && (
            <p style={{ margin: '6px 0 0' }}>Choose a new provider under <button type="button" className="u-link" onClick={() => useSettings.getState().setCategory('models')}>Models and providers</button>.</p>
          )}
        </div>
      )}
      <div className="u-note-box u-row" style={{ alignItems: 'flex-start', marginTop: 10 }}>
        <Info size={14} aria-hidden style={{ marginTop: 2 }} />
        <span>Each key is stored server-side and takes effect immediately. The validation status shows whether the provider accepted the key on a test call.</span>
      </div>

      </Section>

      <Section title="Local models — Ollama" summary={reachable === true ? 'reachable' : reachable === false ? 'not reachable' : undefined}>
      <p className="u-help" style={{ margin: '4px 0 6px' }}>Ollama is a local provider — it uses a host URL instead of an API key. The host is probed for reachability after saving.</p>
      {ollamaLoading ? <div className="u-row u-faint"><Loader2 size={14} className="u-spin" /> Loading…</div> : (
        <>
          <div className="u-row" style={{ margin: '6px 0' }}>
            <StatusDot tone={reachable === true ? 'ok' : reachable === false ? 'bad' : undefined} />
            <span className="u-muted">{reachable === true ? 'Ollama server is reachable' : reachable === false ? 'Server not reachable — check that Ollama is running' : 'Reachability unknown'}</span>
          </div>
          <SettingRow rowId="ollama-url" title="Base URL" help="The address of your Ollama server. Default: http://localhost:11434"
            control={<>
              <Input value={baseUrl} onChange={e => setBaseUrl(e.target.value)} onKeyDown={e => e.key === 'Enter' && saveOllama()} placeholder="http://localhost:11434" aria-label="Ollama base URL" />
              <Button onClick={saveOllama} disabled={!baseUrl.trim()} loading={ollamaSaving}>{ollamaSaving ? 'Saving…' : <><Server size={14} /> Save URL</>}</Button>
            </>} />
          {ollamaError && <p className="u-row" style={{ color: 'var(--bad)' }} role="alert"><XCircle size={14} /> {ollamaError}</p>}
        </>
      )}
      </Section>
    </Page>
  )
}
