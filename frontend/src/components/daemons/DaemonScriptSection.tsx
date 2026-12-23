import { useQuery } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { daemonScriptsApi } from '@/api/daemonScripts'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'
import { formatBytes } from '@/lib/utils'
import { Badge, Combobox, Segmented } from '@/ui'

// P-05a — what a daemon does on a run: ask a model (the default), or run a saved script with no model call (no provider, key or tokens).
// In script mode the prompt, trigger message, model, tools and step limit are not used, so the form hides them. Scheduling, retries, pause,
// webhooks, events, projects and the run history work as for any daemon. A script is saved by an agent in a chat (`script_save`); the
// scripts screen (Capabilities, Scripts) lists them.

export default function DaemonScriptSection({ mode, onMode, scriptName, onScriptName, error }: {
  mode: 'agent' | 'script'
  onMode: (m: 'agent' | 'script') => void
  scriptName: string
  onScriptName: (s: string) => void
  error?: string
}) {
  const { data, isLoading, isError, error: loadError } = useQuery({ queryKey: ['daemon-scripts'], queryFn: daemonScriptsApi.list, staleTime: 30_000, enabled: mode === 'script' })
  const scripts = data?.scripts ?? []
  const chosen = scripts.find(s => s.name === scriptName)
  // A saved daemon whose script was deleted still names it: keep it selectable so the form can say what is wrong.
  const options = [...scripts.map(s => ({ value: s.name, label: s.name, meta: formatBytes(s.size_bytes) })), ...(scriptName && !chosen && data ? [{ value: scriptName, label: scriptName, meta: 'not saved' }] : [])]

  return (
    <div className="form-section">
      <h3>What it does</h3>
      <div className="form-row" style={{ marginBottom: mode === 'script' ? undefined : 0 }}>
        <Segmented<'agent' | 'script'> fill label="What the daemon does" value={mode} onChange={onMode}
          options={[{ value: 'agent', label: 'Ask a model' }, { value: 'script', label: 'Run a saved script' }]} />
        <p className="u-help">
          {mode === 'agent'
            ? 'Each run asks the model you choose to follow the instructions below.'
            : 'Each run executes the saved script with no model call. It needs no provider or key and uses no tokens.'}
        </p>
      </div>

      {mode === 'script' && (
        <div className="form-row" style={{ marginBottom: 0 }}>
          <label className="form-label">Script *</label>
          {isLoading && <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> Loading…</p>}
          {isError && <p className="u-help u-risk-msg u-bad">{isUnreachableError(loadError) ? "Couldn't reach the server." : extractErrorDetail(loadError, 'Could not load the saved scripts.')}</p>}
          {data && scripts.length === 0 && (
            <div className="u-inline-note u-warn" role="note">
              No scripts are saved yet. Ask EVA in a chat, for example "report my free disk space every morning": it saves the script (you approve it) and can create this daemon.
            </div>
          )}
          {data && (scripts.length > 0 || scriptName) && (
            <Combobox label="Script" value={scriptName} onChange={onScriptName} options={options} placeholder="Choose a saved script" />
          )}
          {error && <p className="u-risk-msg u-bad" role="alert">{error}</p>}
          {chosen && (
            <div className="u-note-box">
              <div className="u-row"><b>{chosen.name}</b><Badge>{formatBytes(chosen.size_bytes)}</Badge></div>
              {chosen.used_by.length > 0 && <div className="u-help">Run by: {chosen.used_by.join(', ')}</div>}
              {chosen.description && <div className="u-help">{chosen.description}</div>}
              {chosen.warning && <div className="u-help u-risk-msg u-bad">Warning: {chosen.warning}</div>}
            </div>
          )}
          <p className="u-help">If the script is changed outside EVA after it was saved, the run is refused until it is saved again.</p>
        </div>
      )}
    </div>
  )
}
