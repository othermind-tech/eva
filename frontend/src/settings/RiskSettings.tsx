import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { providersApi } from '@/api/tools'
import { sessionApi } from '@/api/session'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'
import { chatReadyProviderOptions, modelOptions } from '@/lib/providers'
import type { AnalyzerScope, DecisionAnalyzer, DecisionAnalyzerRequest, ProviderListItem, RiskGuard } from '@/types/api'
import { Badge, Button, Collapsible, Combobox, Input, Segmented, SettingRow, Switch } from '@/ui'

// S-12 — the risk gate. EVA rates every call that changes something as low, medium or high risk with fixed rules (no model) and asks
// first when the rating reaches the user's level, whatever the tool approval says. Two settings: when it asks (`risk_guard`), and an
// optional second opinion (`decision_analyzer`) from a model or a service the user picks. Both are saved with PATCH /session/permissions
// (not through the session autosave, which sends the whole config), and `POST /set-session` leaves them alone.

const offline = "Couldn't reach the server. Check your connection and try again."

// The server refuses to change permissions until the session has a model (424 provider_not_configured), and its message talks about
// POST /set-session, which means nothing to a person. Every other answer (a 422 with a plain sentence) is shown as written.
function saveErrorText(err: unknown, fallback: string): string {
  if (isUnreachableError(err)) return offline
  const e = err as { status?: number; detail?: { error_code?: string } | string }
  if (e.status === 424 && typeof e.detail === 'object' && e.detail?.error_code === 'provider_not_configured') {
    return 'Choose a model first (Settings, Models and providers), then change this setting.'
  }
  return extractErrorDetail(err, fallback)
}

function usePermissions() {
  return useQuery({ queryKey: ['session-permissions'], queryFn: sessionApi.getPermissions, staleTime: 0 })
}

// ── When EVA asks ─────────────────────────────────────────────────────────────────────────────────────────────────────────────────

const GUARD_HELP: Record<RiskGuard, string> = {
  high:   'EVA asks before a call it judges high risk. This is the default.',
  medium: 'EVA also asks before medium-risk calls. You will be asked more often.',
  off:    'EVA never asks because of risk. Your tool approval and the older safety blocks still apply.',
}

export function RiskGuardRow() {
  const queryClient = useQueryClient()
  const { data, isLoading, isError, error, refetch } = usePermissions()
  const [message, setMessage] = useState<string | null>(null)
  const value: RiskGuard = data?.risk_guard ?? 'high'

  const { mutate, isPending, variables } = useMutation({
    mutationFn: (v: RiskGuard) => sessionApi.updatePermissions({ risk_guard: v }),
    onSuccess: (res, v) => {
      queryClient.setQueryData(['session-permissions'], (old: typeof data) => (old ? { ...old, risk_guard: res.risk_guard ?? v } : old))
      setMessage(null)
    },
    onError: err => setMessage(saveErrorText(err, 'Could not save the setting.')),
  })
  const shown: RiskGuard = isPending && variables ? variables : value

  return (
    <SettingRow rowId="risk-guard" block title="Ask before risky actions"
      help={<>
        EVA rates every call that changes something as low, medium or high risk, using fixed rules and no model: what the tool is, what a command can do, what is sent where, and whether this run has just read text from outside EVA (a web page, an outside tool). A call at or above this level asks first, whatever the tool approval says. {GUARD_HELP[shown]}{' '}
        In a daemon run nobody can be asked, so a risky call is refused.
      </>}
      control={isError ? (
        <span className="u-row u-risk-msg u-bad">{isUnreachableError(error) ? "Couldn't reach the server." : extractErrorDetail(error, 'Could not load the setting.')} <Button size="sm" onClick={() => { void refetch() }}>Try again</Button></span>
      ) : (
        <Segmented<RiskGuard> label="Ask before risky actions" value={shown} onChange={v => { if (v !== value) { setMessage(null); mutate(v) } }}
          options={[{ value: 'high', label: 'High risk only' }, { value: 'medium', label: 'Medium and high' }, { value: 'off', label: 'Never' }]} />
      )}>
      {isLoading && <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> Loading…</p>}
      {shown === 'off' && <div className="u-inline-note u-warn" role="note">With this off, a risky command can run without a question. Only use it when you trust what EVA is working on, or for a daemon that must run unattended.</div>}
      <p className="u-help">It is a safety net, not a guarantee. The rules read the command line and any code written in it, not a script file written earlier and run later, and a file downloaded and read later does not count as outside text. They can be wrong in both directions.</p>
      {message && <div className="u-inline-note u-bad" role="alert">{message}</div>}
    </SettingRow>
  )
}

// ── The second opinion ───────────────────────────────────────────────────────────────────────────────────────────────────────────

type Kind = 'none' | 'model' | 'endpoint'
interface Draft { kind: Kind; provider: string; model: string; url: string; scope: AnalyzerScope; timeout: string; share: boolean; token: string }

const DEFAULT_TIMEOUT = 8   // seconds: the backend's default

const draftOf = (a: DecisionAnalyzer | null | undefined): Draft => ({
  kind: a?.kind ?? 'none', provider: a?.provider ?? '', model: a?.model ?? '', url: a?.url ?? '',
  scope: a?.scope ?? 'risky', timeout: String(a?.timeout_seconds ?? DEFAULT_TIMEOUT), share: a?.share_task ?? false, token: '',
})

function requestOf(d: Draft): DecisionAnalyzerRequest {
  if (d.kind === 'none') return { kind: 'none' }
  const common = { scope: d.scope, timeout_seconds: Number(d.timeout), share_task: d.share }
  return d.kind === 'model' ? { kind: 'model', provider: d.provider, model: d.model, ...common } : { kind: 'endpoint', url: d.url.trim(), ...common }
}

export function DecisionAnalyzerForm() {
  const queryClient = useQueryClient()
  const { data, isLoading, isError, error, refetch } = usePermissions()
  const saved = data?.decision_analyzer ?? null
  const [draft, setDraft] = useState<Draft | null>(null)          // null = the user has not changed anything: the form shows what is saved
  const [message, setMessage] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)
  const d = draft ?? draftOf(saved)
  const patch = (p: Partial<Draft>) => { setMessage(null); setDraft({ ...d, ...p }) }
  const dirty = draft !== null

  const { data: providers = [] } = useQuery<ProviderListItem[]>({ queryKey: ['providers'], queryFn: providersApi.list, staleTime: 5 * 60_000 })
  const { data: models, isLoading: modelsLoading } = useQuery({
    queryKey: ['analyzer-models', d.provider], queryFn: () => providersApi.getModels(d.provider), enabled: d.kind === 'model' && !!d.provider, staleTime: 60_000,
  })

  const { mutate: save, isPending: saving } = useMutation({
    mutationFn: (v: { req: DecisionAnalyzerRequest; token?: string }) =>
      sessionApi.updatePermissions({ decision_analyzer: v.req, ...(v.token !== undefined ? { decision_analyzer_token: v.token } : {}) }),
    onSuccess: (res, v) => {
      queryClient.setQueryData(['session-permissions'], (old: typeof data) => (old ? { ...old, decision_analyzer: res.decision_analyzer ?? null } : old))
      void queryClient.invalidateQueries({ queryKey: ['session-permissions'] })   // the saved view also says whether a token is stored
      setDraft(null)
      setMessage({ kind: 'ok', text: v.req.kind === 'none' ? 'Turned off.' : 'Saved.' })
    },
    // 422 carries a sentence for a person (a bad address, a time out of range): shown as it came
    onError: err => setMessage({ kind: 'error', text: saveErrorText(err, 'Could not save the second opinion.') }),
  })

  const { mutate: clearToken, isPending: clearing } = useMutation({
    mutationFn: () => sessionApi.updatePermissions({ decision_analyzer_token: '' }),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: ['session-permissions'] }); setMessage({ kind: 'ok', text: 'The saved token was removed.' }) },
    onError: err => setMessage({ kind: 'error', text: saveErrorText(err, 'Could not remove the token.') }),
  })

  const incomplete = (d.kind === 'model' && (!d.provider || !d.model)) || (d.kind === 'endpoint' && !d.url.trim())
  const onSave = () => {
    const secs = Number(d.timeout)
    if (d.kind !== 'none' && (!Number.isFinite(secs) || secs < 1 || secs > 60)) { setMessage({ kind: 'error', text: 'The time to wait must be between 1 and 60 seconds.' }); return }
    setMessage(null)
    save({ req: requestOf(d), ...(d.kind === 'endpoint' && d.token !== '' ? { token: d.token } : {}) })
  }

  if (isError) return <p className="u-risk-msg u-bad">{isUnreachableError(error) ? "Couldn't reach the server." : extractErrorDetail(error, 'Could not load the setting.')} <Button size="sm" onClick={() => { void refetch() }}>Try again</Button></p>

  return (
    <div className="u-risk-form" data-row="decision-analyzer">
      <p className="u-help">
        Before EVA runs a call it can send a description of it to a model or a service you choose and ask how risky it is. The answer can only make a call riskier, never safer: at worst you get one more question. If it fails or is slow it is ignored.
      </p>
      <div className="u-note-box">
        <b>What is sent:</b> the tool, its arguments (secrets hidden, long values cut), what EVA&rsquo;s own rules concluded, and whether the run has read text from outside EVA. Nothing about your request unless you tick the box below. A model you pick receives this call by the same route as your chats; a service receives it over the network.
      </div>

      {isLoading ? <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> Loading…</p> : (
        <>
          <SettingRow title="Second opinion" help="Off by default." control={
            <Segmented<Kind> label="Second opinion" value={d.kind} onChange={k => patch({ kind: k })}
              options={[{ value: 'none', label: 'Off' }, { value: 'model', label: 'A model' }, { value: 'endpoint', label: 'A decision service' }]} />} />

          {d.kind === 'model' && (
            <SettingRow title="Model" help="Any provider and model you can already use, for example a small model tuned for safety." control={
              <div className="u-row">
                <Combobox label="Provider" value={d.provider} onChange={v => patch({ provider: v, model: '' })} options={chatReadyProviderOptions(providers, d.provider)} placeholder="Provider" />
                <Combobox label="Model" value={d.model} onChange={v => patch({ model: v })} options={modelOptions(models?.models ?? [], d.model, !modelsLoading)} loading={modelsLoading} disabled={!d.provider} placeholder="Model" />
              </div>} />
          )}

          {d.kind === 'endpoint' && (
            <>
              <SettingRow title="Address" help="https, unless the service runs on this computer." control={
                <Input aria-label="Address of the decision service" value={d.url} onChange={e => patch({ url: e.target.value })} placeholder="https://" spellCheck={false} />} />
              <SettingRow title="Token" help={saved?.kind === 'endpoint' && saved.token_set ? 'A token is saved on this computer. Leave this empty to keep it, or type a new one to replace it.' : 'Sent as a bearer token. Stored in the operating system’s credential store, never shown again.'} control={
                <div className="u-row">
                  {saved?.kind === 'endpoint' && saved.token_set && <Badge tone="ok">Token saved</Badge>}
                  <Input type="password" autoComplete="off" aria-label="Token of the decision service" value={d.token} onChange={e => patch({ token: e.target.value })} placeholder={saved?.token_set ? 'Keep the saved token' : 'Token (optional)'} />
                  {saved?.kind === 'endpoint' && saved.token_set && <Button size="sm" onClick={() => clearToken()} loading={clearing}>Remove token</Button>}
                </div>} />
            </>
          )}

          {d.kind !== 'none' && (
            <>
              <SettingRow title="Which calls" help={d.scope === 'risky' ? 'Only calls EVA’s rules judged medium risk.' : 'Every call that changes something and that EVA was not already going to ask about.'} control={
                <Segmented<AnalyzerScope> label="Which calls" value={d.scope} onChange={s => patch({ scope: s })}
                  options={[{ value: 'risky', label: 'Medium-risk calls' }, { value: 'all', label: 'Every changing call' }]} />} />
              <SettingRow title="Wait at most" help="Seconds, from 1 to 60. After that the answer is ignored." control={
                <Input type="number" min={1} max={60} step={1} className="u-risk-time" aria-label="Seconds to wait" value={d.timeout} onChange={e => patch({ timeout: e.target.value })} />} />
              <SettingRow title="Send my request too" help="Also sends the first 500 characters of what you asked, so the judge knows the task. Off sends nothing but the call." control={
                <Switch label="Send my request too" checked={d.share} onCheckedChange={v => patch({ share: v })} />} />
            </>
          )}

          <div className="u-row">
            <Button variant="primary" onClick={onSave} loading={saving} disabled={!dirty || incomplete}>Save</Button>
            {dirty && !saving && <Button variant="ghost" onClick={() => { setDraft(null); setMessage(null) }}>Revert</Button>}
            {message?.kind === 'ok' && <span className="u-risk-msg u-ok" role="status">{message.text}</span>}
          </div>
          {message?.kind === 'error' && <div className="u-inline-note u-bad" role="alert">{message.text}</div>}

          <Collapsible title="How a decision service is called" defaultOpen={false}>
            <p className="u-help">
              EVA sends <code>POST</code> to the address with <code>Authorization: Bearer &lt;token&gt;</code> (only when a token is saved) and a JSON body: <code>version</code>, <code>tool</code>, <code>authority</code>, <code>effects</code>, <code>arguments</code>, <code>floor</code> (what EVA&rsquo;s rules concluded: <code>risk</code> and <code>reasons</code>) and <code>context</code> (<code>execution_mode</code>, <code>untrusted_origins</code>, and <code>task</code> only when you share your request). It answers <code>200</code> with <code>{'{'}"risk": "low" | "medium" | "high", "reasons": [...], "confidence": 0 to 1{'}'}</code> (confidence is optional). Redirects are not followed; any other answer, an error or a timeout is ignored.
            </p>
          </Collapsible>
        </>
      )}
    </div>
  )
}
