import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ShieldAlert, Loader2, CheckCircle2, ChevronDown, ChevronRight } from 'lucide-react'
import { sessionApi } from '@/api/session'
import { useSessionStore } from '@/store/sessionStore'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'

// S-13 — "Protected files and folders". EVA asks before a file tool touches a protected file or folder
// (credential files such as .env and keys, EVA's own files, and this list). The built-in list is read-only here;
// the user's own list is edited as one pattern per line and saved with PATCH /session/permissions, whose 422
// message (a bad pattern, too many, a line break) is shown as it came.

const EXAMPLES: { pattern: string; meaning: string }[] = [
  { pattern: '.env',               meaning: 'a file or folder with this name, anywhere' },
  { pattern: '*.pem',              meaning: 'every file ending in .pem' },
  { pattern: 'secrets/',           meaning: 'a folder (and everything in it)' },
  { pattern: '**/private/',        meaning: 'a folder named private, at any depth' },
  { pattern: '~/vault',            meaning: 'one exact path (C:/Users/me/keys works too)' },
  { pattern: '!**/.env.example',   meaning: 'an exception: this is NOT protected (the last matching line wins)' },
]

const toLines = (text: string): string[] => text.split('\n').map(l => l.trim()).filter(Boolean)

export default function ProtectedPathsEditor() {
  const queryClient = useQueryClient()
  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['session-permissions'],
    queryFn:  sessionApi.getPermissions,
    staleTime: 0,
  })

  const saved = data?.protected_paths ?? []
  // null = the user has not typed: the box shows the server's list. Typing makes it the user's own text.
  const [draft, setDraft] = useState<string | null>(null)
  const [showDefaults, setShowDefaults] = useState(false)
  const [showHelp, setShowHelp] = useState(false)
  const [message, setMessage] = useState<{ kind: 'error' | 'ok'; text: string } | null>(null)

  const text  = draft ?? saved.join('\n')
  const dirty = draft !== null && JSON.stringify(toLines(draft)) !== JSON.stringify(saved)

  const { mutate: save, isPending: saving } = useMutation({
    mutationFn: () => sessionApi.updatePermissions({ protected_paths: toLines(text) }),
    onSuccess: res => {
      // Keep the shared session config in step without marking it dirty: the autosave sends the whole config, and
      // a stale list there would overwrite what was just saved.
      useSessionStore.setState(s => ({ config: { ...s.config, protected_paths: res.protected_paths } }))
      queryClient.setQueryData(['session-permissions'], (old: typeof data) => (old ? { ...old, protected_paths: res.protected_paths } : old))
      setDraft(null)
      setMessage({ kind: 'ok', text: 'Saved.' })
    },
    onError: err => {
      setMessage({
        kind: 'error',
        text: isUnreachableError(err)
          ? "Couldn't reach the server. Check your connection and try again."
          : extractErrorDetail(err, 'Could not save the list.'),
      })
    },
  })

  const defaults = data?.protected_paths_defaults ?? []
  const defaultsOn = data?.protected_paths_defaults_enabled !== false && defaults.length > 0

  return (
    <div style={{ background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 'var(--r-surf)', padding: '13px 14px', display: 'flex', flexDirection: 'column', gap: 10 }}>
      {/* Head */}
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 9 }}>
        <div style={{ width: 26, height: 26, borderRadius: 'var(--r-ctl)', background: 'var(--bad-bg)', color: 'var(--bad)', display: 'grid', placeItems: 'center', flexShrink: 0 }}>
          <ShieldAlert size={13} />
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>
          <p style={{ fontSize: 'var(--fs-sm)', fontWeight: 600, color: 'var(--text)', margin: 0 }}>Protected files and folders</p>
          <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', margin: '2px 0 0', lineHeight: 1.45 }}>
            EVA asks you before a file tool reads or changes anything that matches. Credential files and EVA's own files are protected already; add your own below.
          </p>
        </div>
      </div>

      {isLoading && (
        <div className="flex items-center gap-2 text-xs" style={{ color: 'var(--text-3)' }}>
          <Loader2 size={11} className="u-spin" /> Loading…
        </div>
      )}

      {isError && (
        <div className="flex items-center gap-2 text-xs" style={{ color: 'var(--bad)' }}>
          {isUnreachableError(error) ? "Couldn't reach the server." : extractErrorDetail(error, 'Could not load the list.')}
          <button className="btn ghost" style={{ fontSize: 'var(--fs-xs)', padding: '2px 8px' }} onClick={() => { void refetch() }}>Try again</button>
        </div>
      )}

      {data && (
        <>
          {/* Your own list */}
          <div>
            <label style={{ fontSize: 'var(--fs-xs)', fontWeight: 600, color: 'var(--text-2)', display: 'block', marginBottom: 5 }}>
              Your list <span style={{ fontWeight: 400, color: 'var(--text-3)' }}>(one pattern per line)</span>
            </label>
            <textarea
              value={text}
              onChange={e => { setDraft(e.target.value); setMessage(null) }}
              rows={Math.min(10, Math.max(3, text.split('\n').length + 1))}
              spellCheck={false}
              placeholder={'secrets/\n*.pem\n~/vault\n!**/.env.example'}
              className="w-full resize-y text-xs outline-none"
              style={{
                background: 'var(--bg)', border: '1px solid var(--border)', borderRadius: 'var(--r-ctl)',
                padding: '8px 10px', color: 'var(--text)', fontFamily: 'var(--font-mono)', lineHeight: 1.6,
              }}
            />
          </div>

          <div className="flex items-center gap-2">
            <button
              className="btn primary"
              style={{ fontSize: 'var(--fs-xs)', padding: '4px 12px' }}
              disabled={!dirty || saving}
              onClick={() => { setMessage(null); save() }}
            >
              {saving ? <><Loader2 size={10} className="u-spin" /> Saving…</> : 'Save list'}
            </button>
            {dirty && !saving && (
              <button
                className="btn ghost"
                style={{ fontSize: 'var(--fs-xs)', padding: '4px 10px' }}
                onClick={() => { setDraft(null); setMessage(null) }}
              >
                Revert
              </button>
            )}
            {message?.kind === 'ok' && (
              <span className="flex items-center gap-1" style={{ fontSize: 'var(--fs-xs)', color: 'var(--ok)' }}>
                <CheckCircle2 size={11} /> {message.text}
              </span>
            )}
          </div>

          {message?.kind === 'error' && (
            <div className="rounded-lg p-2.5 text-xs" style={{ background: 'var(--bad-bg)', border: '1px solid color-mix(in srgb, var(--bad) 30%, transparent)', color: 'var(--bad)', lineHeight: 1.5 }}>
              {message.text}
            </div>
          )}

          {/* How patterns work */}
          <div>
            <button
              onClick={() => setShowHelp(v => !v)}
              className="flex items-center gap-1.5 text-xs"
              style={{ color: 'var(--text-3)' }}
            >
              {showHelp ? <ChevronDown size={11} /> : <ChevronRight size={11} />} How patterns work
            </button>
            {showHelp && (
              <div style={{ marginTop: 6, display: 'flex', flexDirection: 'column', gap: 4 }}>
                {EXAMPLES.map(ex => (
                  <div key={ex.pattern} className="flex gap-3 text-xs" style={{ lineHeight: 1.5 }}>
                    <code style={{ flexShrink: 0, minWidth: 130, color: 'var(--accent)', fontFamily: 'var(--font-mono)', fontSize: 'var(--fs-xs)' }}>{ex.pattern}</code>
                    <span style={{ color: 'var(--text-3)' }}>{ex.meaning}</span>
                  </div>
                ))}
                <p className="text-xs" style={{ color: 'var(--text-3)', margin: '4px 0 0', lineHeight: 1.5 }}>
                  A line starting with <code>!</code> also works on the built-in list below: it lets you allow something EVA would otherwise ask about.
                </p>
              </div>
            )}
          </div>

          {/* Built-in list, read-only */}
          <div>
            <button
              onClick={() => setShowDefaults(v => !v)}
              className="flex items-center gap-1.5 text-xs"
              style={{ color: 'var(--text-3)' }}
            >
              {showDefaults ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
              Built-in list {defaultsOn ? `(${defaults.length}, read-only)` : '(off)'}
            </button>
            {showDefaults && (
              defaultsOn ? (
                <div style={{ marginTop: 6, display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                  {defaults.map(p => (
                    <code key={p} style={{ fontSize: 'var(--fs-xs)', padding: '2px 7px', borderRadius: 5, background: 'var(--bg)', border: '1px solid var(--border)', color: 'var(--text-2)', fontFamily: 'var(--font-mono)' }}>
                      {p}
                    </code>
                  ))}
                </div>
              ) : (
                <p className="text-xs" style={{ color: 'var(--text-3)', margin: '6px 0 0' }}>
                  The built-in list is switched off for this installation. Only your own list applies.
                </p>
              )
            )}
          </div>
        </>
      )}
    </div>
  )
}
