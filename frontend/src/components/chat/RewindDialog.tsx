import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { Loader2, History, AlertTriangle } from 'lucide-react'
import { conversationsApi } from '@/api/conversations'
import { useRewindPreview } from '@/hooks/useRewindPreview'
import { MODE_INFO, defaultMode, offeredModes, errorCode, rewindErrorText, splitPath } from '@/lib/rewind'
import type { RewindMode, RewindPreview, RewindResult } from '@/types/api'
import { Button, Dialog } from '@/ui'

// TR-08 / TR-09 — the Rewind dialog. Filled from GET …/rewind-preview; nothing is touched until Rewind is pressed
// (the backend refuses a rewind without `confirm: true`). The three modes appear only when there is something to
// put back; otherwise this is the plain conversation rewind with no choice.

const MAX_LISTED = 8

const sectionStyle: React.CSSProperties = { borderTop: '1px solid var(--border)', paddingTop: 10, marginTop: 10 }
const headStyle: React.CSSProperties = { fontSize: 'var(--fs-xs)', fontWeight: 600, color: 'var(--text-2)', margin: '0 0 5px' }
const rowStyle: React.CSSProperties = { display: 'flex', justifyContent: 'space-between', gap: 10, fontSize: 'var(--fs-xs)', lineHeight: 1.6, color: 'var(--text-2)' }
const monoStyle: React.CSSProperties = { fontFamily: 'var(--font-mono)', fontSize: 'var(--fs-xs)', wordBreak: 'break-all' }
const tagStyle: React.CSSProperties = { fontSize: 'var(--fs-xs)', padding: '1px 6px', borderRadius: 4, background: 'var(--surface-3) 6%, transparent))', color: 'var(--text-3)', flexShrink: 0, alignSelf: 'flex-start' }

const ACTION_LABEL: Record<string, string> = { restore: 'restore', delete: 'delete', mkdir: 'remove folder' }

// File name in front, the folder small and muted behind it (the full path is the tooltip)
function PathLabel({ path }: { path: string }) {
  const { name, dir } = splitPath(path)
  return (
    <span title={path} style={{ minWidth: 0 }}>
      <span style={monoStyle}>{name}</span>
      {dir && <span style={{ display: 'block', fontSize: 'var(--fs-xs)', color: 'var(--text-3)', fontFamily: 'var(--font-mono)', wordBreak: 'break-all' }}>{dir}</span>}
    </span>
  )
}

function More({ total, shown }: { total: number; shown: number }) {
  if (total <= shown) return null
  return <div style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>…and {total - shown} more</div>
}

interface Props {
  conversationId: string
  messageId:      string
  originalText:   string
  messageCount:   number      // your messages from this one to the end (what a conversation rewind removes, with the answers)
  onClose:        () => void
  onDone:         (result: RewindResult, putBackText: string | null, yourMessages: number) => void
}

export default function RewindDialog({ conversationId, messageId, originalText, messageCount, onClose, onDone }: Props) {
  const preview = useRewindPreview(conversationId, messageId)
  const p: RewindPreview | undefined = preview.data

  const [chosen, setChosen]       = useState<RewindMode | null>(null)
  const [skipped, setSkipped]     = useState<Set<string>>(new Set())   // conflicts the user chose NOT to overwrite
  const [memory, setMemory]       = useState<'delete' | 'keep' | null>(null)
  const [remember, setRemember]   = useState(false)
  const [forceAsk, setForceAsk]   = useState(false)                    // the backend said it needs the memory choice
  const [error, setError]         = useState<string | null>(null)

  const mode: RewindMode = chosen ?? (p ? defaultMode(p) : 'conversation_only')
  const cuts    = mode !== 'changes_only'          // the conversation is cut
  const changes = mode !== 'conversation_only'     // files and other changes are put back

  const facts        = p?.memory_facts ?? []
  const standing     = p && p.memory_choice !== 'ask' ? p.memory_choice : null
  const askMemory    = cuts && (facts.length > 0 || forceAsk) && !standing
  const showStanding = cuts && facts.length > 0 && !!standing

  const { mutate, isPending } = useMutation({
    mutationFn: () => {
      const effective = standing && facts.length > 0 ? standing : memory
      return conversationsApi.rewind(conversationId, {
        to_message_id: messageId,
        mode,
        confirm: true,
        ...(changes && skipped.size > 0 ? { skip_paths: [...skipped] } : {}),
        ...(cuts && effective ? { memory_facts: effective } : {}),
        ...(cuts && !standing && effective && remember ? { remember_memory_choice: true } : {}),
      })
    },
    onSuccess: res => onDone(res, cuts ? originalText : null, messageCount),
    onError: err => {
      if (errorCode(err) === 'memory_choice_required') {
        setForceAsk(true)
        setError('EVA learned something in these messages. Choose what to do with it, then rewind again.')
        return
      }
      setError(rewindErrorText(err, 'Could not rewind this conversation.'))
    },
  })

  const submit = () => {
    setError(null)
    if (cuts && askMemory && facts.length > 0 && !memory) { setError('Choose what to do with what EVA learned in these messages.'); return }
    mutate()
  }

  const predates = !!p && p.from_message_id === null   // a conversation from before the record: nothing to rewind
  const modes    = p ? offeredModes(p) : []
  const nFiles   = p?.files.length ?? 0

  return (
    <Dialog open onOpenChange={o => { if (!o && !isPending) onClose() }} title="Rewind conversation" icon={<History size={14} />} width={600}
      footer={<>
        <span className="u-faint" style={{ fontSize: 'var(--fs-xs)' }}>{p && !predates ? 'You can undo this until you send the next message.' : ''}</span>
        <span className="u-grow" />
        <Button onClick={onClose} disabled={isPending}>Cancel</Button>
        {p && !predates && (
          <Button variant="danger" onClick={submit} disabled={isPending} loading={isPending}>
            {isPending ? 'Rewinding…' : mode === 'changes_only' ? 'Restore changes' : 'Rewind'}
          </Button>
        )}
      </>}>
      <div style={{ display: 'flex', flexDirection: 'column' }}>
        <p style={{ margin: '0 0 10px', fontSize: 'var(--fs-xs)', color: 'var(--text-3)', lineHeight: 1.5 }}>
          {changes && !cuts ? 'The conversation stays as it is.' : 'Go back to before this message. The text goes back into the message box.'}
        </p>
        <p style={{ margin: '0 0 12px', padding: '6px 9px', borderRadius: 6, background: 'var(--bg)', border: '1px solid var(--border)', fontSize: 'var(--fs-xs)', color: 'var(--text-2)', fontFamily: 'var(--font-mono)', lineHeight: 1.5, display: '-webkit-box', WebkitLineClamp: 3, WebkitBoxOrient: 'vertical', overflow: 'hidden', wordBreak: 'break-word' }}>
          {originalText}
        </p>

        {preview.isLoading && (
          <div className="flex items-center gap-2" style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', padding: '12px 0' }}>
            <Loader2 size={12} className="u-spin" /> Checking what a rewind would do…
          </div>
        )}

        {preview.isError && (
          <div style={{ fontSize: 'var(--fs-xs)', color: 'var(--bad)', padding: '8px 0' }}>
            {rewindErrorText(preview.error, 'Could not check what a rewind would do.')}
            <button className="btn ghost" style={{ fontSize: 'var(--fs-xs)', padding: '2px 8px', marginLeft: 8 }} onClick={() => { void preview.refetch() }}>Try again</button>
          </div>
        )}

        {p && predates && (
          <p style={{ fontSize: 'var(--fs-sm)', color: 'var(--text-2)', lineHeight: 1.6 }}>
            This conversation was created before the conversation record existed, so it can be read but not rewound.
          </p>
        )}

        {p && !predates && (
          <>
            {/* The mode (only when there is something to put back) */}
            {modes.length > 1 ? (
              <div role="radiogroup" aria-label="What to restore" style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                {modes.map(m => {
                  const on = m === mode
                  return (
                    <button
                      key={m} role="radio" aria-checked={on}
                      onClick={() => { setChosen(m); setError(null) }}
                      className="flex items-start gap-2.5 text-left"
                      style={{ padding: '8px 10px', borderRadius: 'var(--r-ctl)', border: on ? '1.5px solid var(--accent)' : '1px solid var(--border)', background: on ? 'var(--accent-bg)' : 'transparent' }}
                    >
                      <span style={{ width: 14, height: 14, borderRadius: '50%', flexShrink: 0, marginTop: 3, border: on ? '4.5px solid var(--accent)' : '1.5px solid var(--border-2))' }} />
                      <span>
                        <span style={{ display: 'block', fontSize: 'var(--fs-sm)', fontWeight: 600, color: 'var(--text)' }}>{MODE_INFO[m].name}</span>
                        <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', lineHeight: 1.5 }}>{MODE_INFO[m].description}</span>
                      </span>
                    </button>
                  )
                })}
              </div>
            ) : (
              <p style={{ margin: 0, fontSize: 'var(--fs-xs)', color: 'var(--text-3)', lineHeight: 1.5 }}>
                Later messages are removed. Nothing EVA changed after this point can be put back, so only the conversation is rewound.
              </p>
            )}

            {p.restore_points_missing > 0 && (
              <p style={{ margin: '8px 0 0', fontSize: 'var(--fs-xs)', color: 'var(--warn)', lineHeight: 1.5 }}>
                {p.restore_points_missing === 1 ? '1 file' : `${p.restore_points_missing} files`} can no longer be restored: the saved {p.restore_points_missing === 1 ? 'copy was' : 'copies were'} dropped to keep EVA's storage small.
                {!p.has_changes && ' You can still rewind the conversation.'}
              </p>
            )}

            {cuts && (
              <div style={sectionStyle}>
                <p style={headStyle}>Will be removed</p>
                <div style={rowStyle}>
                  <span>This message and everything after it, with EVA's answers</span>
                  <span style={tagStyle}>{messageCount === 1 ? 'your message' : `${messageCount} of your messages`}</span>
                </div>
              </div>
            )}

            {changes && p.has_changes && (
              <div style={sectionStyle}>
                <p style={headStyle}>Will be put back</p>
                {p.files.slice(0, MAX_LISTED).map(f => (
                  <div key={f.path} style={rowStyle}>
                    <PathLabel path={f.path} />
                    <span style={tagStyle}>{ACTION_LABEL[f.action] ?? f.action}</span>
                  </div>
                ))}
                <More total={nFiles} shown={MAX_LISTED} />
                {p.entities.slice(0, MAX_LISTED).map((e, i) => (
                  <div key={e.effect_id ?? i} style={rowStyle}><span>{e.line}</span><span style={tagStyle}>undo</span></div>
                ))}
                <More total={p.entities.length} shown={MAX_LISTED} />
                {p.shell_commands.map((c, i) => (
                  <div key={i} style={rowStyle}>
                    <span>{c.line}</span>
                    {c.counts && <span style={tagStyle}>{[c.counts.created && `${c.counts.created} new`, c.counts.modified && `${c.counts.modified} changed`, c.counts.deleted && `${c.counts.deleted} deleted`].filter(Boolean).join(', ')}</span>}
                  </div>
                ))}
                {p.scan_incomplete && (
                  <p style={{ margin: '4px 0 0', fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>
                    EVA stopped scanning a shell command's changes at its file limit, so some may be missing from this list.
                  </p>
                )}
              </div>
            )}

            {changes && p.conflicts.length > 0 && (
              <div style={sectionStyle}>
                <p style={headStyle}>Changed since EVA last wrote them</p>
                <p style={{ margin: '0 0 4px', fontSize: 'var(--fs-xs)', color: 'var(--text-3)', lineHeight: 1.5 }}>
                  Someone changed {p.conflicts.length === 1 ? 'this file' : 'these files'} after EVA. Ticked files are put back anyway, after EVA saves a safety copy of what is there now. Untick a file to leave it as it is.
                </p>
                {p.conflicts.map(path => (
                  <label key={path} className="flex items-center gap-2" style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-2)', cursor: 'pointer', padding: '1px 0' }}>
                    <input
                      type="checkbox" checked={!skipped.has(path)}
                      onChange={e => setSkipped(s => { const n = new Set(s); if (e.target.checked) n.delete(path); else n.add(path); return n })}
                    />
                    <PathLabel path={path} />
                  </label>
                ))}
              </div>
            )}

            {changes && p.cannot_undo.length > 0 && (
              <div style={{ ...sectionStyle, background: 'color-mix(in srgb, var(--warn) 7%, transparent)', border: '1px solid color-mix(in srgb, var(--warn) 25%, transparent)', borderRadius: 'var(--r-ctl)', padding: '8px 10px' }}>
                <p style={{ ...headStyle, color: 'var(--warn)' }} className="flex items-center gap-1.5">
                  <AlertTriangle size={12} /> Cannot be undone
                </p>
                {p.cannot_undo.map((line, i) => <div key={i} style={{ ...rowStyle, color: 'var(--text-2)' }}>{line}</div>)}
              </div>
            )}

            {changes && p.not_restored.length > 0 && (
              <div style={sectionStyle}>
                <p style={headStyle}>Not restored</p>
                {p.not_restored.slice(0, MAX_LISTED).map((n, i) => (
                  <div key={n.path + i} style={rowStyle}>
                    <PathLabel path={n.path} />
                    <span style={tagStyle}>{n.reason_text ?? n.reason}</span>
                  </div>
                ))}
                <More total={p.not_restored.length} shown={MAX_LISTED} />
              </div>
            )}

            {(askMemory || showStanding) && (
              <div style={sectionStyle}>
                <p style={headStyle}>
                  {facts.length > 0 ? `EVA learned ${facts.length === 1 ? 'something' : `${facts.length} things`} in these messages` : 'What EVA learned in these messages'}
                </p>
                {facts.slice(0, MAX_LISTED).map(f => <div key={f.id} style={rowStyle}><span>"{f.text}"</span></div>)}
                <More total={facts.length} shown={MAX_LISTED} />
                {showStanding && (
                  <p style={{ margin: '4px 0 0', fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>
                    Your setting: {standing === 'delete' ? 'delete them' : 'keep them'}. You can change it in Settings.
                  </p>
                )}
                {askMemory && (
                  <>
                    <div className="flex gap-4" style={{ marginTop: 6 }}>
                      {(['delete', 'keep'] as const).map(c => (
                        <label key={c} className="flex items-center gap-2" style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-2)', cursor: 'pointer' }}>
                          <input type="radio" name="memory-choice" checked={memory === c} onChange={() => { setMemory(c); setError(null) }} />
                          {c === 'delete' ? 'Delete them' : 'Keep them'}
                        </label>
                      ))}
                    </div>
                    <label className="flex items-center gap-2" style={{ marginTop: 5, fontSize: 'var(--fs-xs)', color: 'var(--text-3)', cursor: 'pointer' }}>
                      <input type="checkbox" checked={remember} onChange={e => setRemember(e.target.checked)} />
                      Always do this (you can change it in Settings)
                    </label>
                  </>
                )}
              </div>
            )}
          </>
        )}

        {error && <div className="u-inline-note u-bad" role="alert">{error}</div>}
      </div>
    </Dialog>
  )
}
