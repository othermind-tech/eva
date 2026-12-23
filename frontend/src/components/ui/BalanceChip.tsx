import { Wallet } from 'lucide-react'
import type { BalanceView } from '@/lib/balance'
import { formatClock } from '@/lib/balance'

// The short balance beside the model chip in the chat header. Tooltip: the breakdown and when it was read.
export default function BalanceChip({ view, asOf }: { view: BalanceView; asOf: string | null }) {
  const clock = formatClock(asOf)
  const title = [
    ...view.lines,
    clock ? `As of ${clock}${view.outOfDate ? ' (out of date: the provider could not be reached just now)' : ''}` : null,
  ].filter(Boolean).join('\n')

  const low = view.tone === 'low'
  return (
    <span
      className="chip"
      title={title || undefined}
      style={{
        fontFamily: 'var(--font-mono)', fontSize: 'var(--fs-xs)', cursor: 'default',
        color:       low ? 'var(--bad)' : undefined,
        borderColor: low ? 'color-mix(in srgb, var(--bad) 40%, transparent)' : undefined,
        opacity:    view.outOfDate ? 0.6 : 1,
      }}
    >
      <Wallet size={11} style={{ flexShrink: 0, color: low ? 'var(--bad)' : 'var(--text-3)' }} />
      <span className="max-w-[110px] truncate">{view.headline}</span>
      {view.outOfDate && <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>old</span>}
    </span>
  )
}
