import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { History, Loader2 } from 'lucide-react'
import { sessionApi } from '@/api/session'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'
import type { MemoryFactChoice } from '@/types/api'

// TR-08 — "Rewind": what a rewind does with the things EVA learned (memory facts) in the messages it removes. The
// dialog asks each time unless the user ticked "Always do this"; this is where that standing answer is seen and
// changed back. Saved with PATCH /session/permissions (not through the session autosave: the autosave sends the
// whole config, and a value it did not know about must not be overwritten).

const OPTIONS: { value: MemoryFactChoice; label: string; hint: string }[] = [
  { value: 'ask',    label: 'Ask every time', hint: 'The rewind dialog asks whether to delete or keep what EVA learned in the removed messages.' },
  { value: 'delete', label: 'Delete them',    hint: 'A rewind forgets what EVA learned in the removed messages. Undo brings it back.' },
  { value: 'keep',   label: 'Keep them',      hint: 'A rewind keeps what EVA learned, even though the messages it came from are removed.' },
]

export default function RewindSettings() {
  const queryClient = useQueryClient()
  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['session-permissions'],
    queryFn:  sessionApi.getPermissions,
    staleTime: 0,
  })
  const [message, setMessage] = useState<string | null>(null)
  const value: MemoryFactChoice = data?.memory_fact_rewind_choice ?? 'ask'

  const { mutate, isPending, variables } = useMutation({
    mutationFn: (v: MemoryFactChoice) => sessionApi.updatePermissions({ memory_fact_rewind_choice: v }),
    onSuccess: (res, v) => {
      const saved = res.memory_fact_rewind_choice ?? v
      queryClient.setQueryData(['session-permissions'], (old: typeof data) => (old ? { ...old, memory_fact_rewind_choice: saved } : old))
      setMessage(null)
    },
    onError: err => {
      setMessage(isUnreachableError(err) ? "Couldn't reach the server. Check your connection and try again." : extractErrorDetail(err, 'Could not save the setting.'))
    },
  })

  const shown = isPending && variables ? variables : value
  const hint  = OPTIONS.find(o => o.value === shown)?.hint

  return (
    <div style={{ background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 'var(--r-surf)', padding: '13px 14px', display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 9 }}>
        <div style={{ width: 26, height: 26, borderRadius: 'var(--r-ctl)', background: 'var(--accent-bg)', color: 'var(--accent)', display: 'grid', placeItems: 'center', flexShrink: 0 }}>
          <History size={13} />
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>
          <p style={{ fontSize: 'var(--fs-sm)', fontWeight: 600, color: 'var(--text)', margin: 0 }}>What a rewind does with what EVA learned</p>
          <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', margin: '2px 0 0', lineHeight: 1.45 }}>
            When you rewind a conversation, EVA may have learned things in the messages that are removed.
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
          {isUnreachableError(error) ? "Couldn't reach the server." : extractErrorDetail(error, 'Could not load the setting.')}
          <button className="btn ghost" style={{ fontSize: 'var(--fs-xs)', padding: '2px 8px' }} onClick={() => { void refetch() }}>Try again</button>
        </div>
      )}

      {data && (
        <>
          <div role="radiogroup" aria-label="What a rewind does with what EVA learned" style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            {OPTIONS.map(o => {
              const on = o.value === shown
              return (
                <button
                  key={o.value} role="radio" aria-checked={on} disabled={isPending}
                  onClick={() => { if (o.value !== value) { setMessage(null); mutate(o.value) } }}
                  style={{
                    fontSize: 'var(--fs-xs)', padding: '5px 12px', borderRadius: 'var(--r-ctl)',
                    border: on ? '1.5px solid var(--accent)' : '1px solid var(--border)',
                    background: on ? 'var(--accent-bg)' : 'transparent',
                    color: on ? 'var(--accent)' : 'var(--text-2)',
                  }}
                >
                  {o.label}
                </button>
              )
            })}
          </div>
          {hint && <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', margin: 0, lineHeight: 1.5 }}>{hint}</p>}
          {message && (
            <div className="rounded-lg p-2.5 text-xs" style={{ background: 'var(--bad-bg)', border: '1px solid color-mix(in srgb, var(--bad) 30%, transparent)', color: 'var(--bad)', lineHeight: 1.5 }}>
              {message}
            </div>
          )}
        </>
      )}
    </div>
  )
}
