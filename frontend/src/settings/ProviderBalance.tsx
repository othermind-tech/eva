import { useQuery } from '@tanstack/react-query'
import { Loader2, RefreshCw, Wallet } from 'lucide-react'
import { providersApi } from '@/api/tools'
import { useProviderBalance } from '@/hooks/useProviderBalance'
import { BALANCE_ERROR_TEXT, balanceErrorKind, balanceErrorText, describeBalance, formatClock, formatMoney, spentInEva } from '@/lib/balance'
import { IconButton } from '@/ui'

const TONE: Record<'ok' | 'low' | 'unknown', string> = { ok: 'var(--text-2)', low: 'var(--bad)', unknown: 'var(--text-3)' }

/** One short line on a provider card (only providers with a key are asked; a provider with no balance API shows nothing). */
export function CardBalance({ provider, enabled }: { provider: string; enabled: boolean }) {
  const { data, isError } = useProviderBalance(provider, enabled)
  const view = data ? describeBalance(data, isError) : null
  if (!view) return null
  return (
    <div title={view.lines.join('\n') || undefined} className="u-row u-mono" style={{ marginTop: 6, color: TONE[view.tone], opacity: view.outOfDate ? 0.6 : 1, gap: 4 }}>
      <Wallet size={12} aria-hidden />
      <span className="u-trunc">{view.headline}</span>
      {view.outOfDate && <span className="u-faint">old</span>}
    </div>
  )
}

/** The selected provider's balance in full: the figure, its breakdown, when it was read, a manual refresh, and the failure states. */
export function BalanceDetail({ provider, configured, isLocal }: { provider: string; configured: boolean; isLocal: boolean }) {
  const enabled = configured && !isLocal
  const { data, isLoading, isError, error, refetch, isFetching } = useProviderBalance(provider, enabled)
  const unsupported = data?.supported === false
  const { data: costs } = useQuery({ queryKey: ['provider-costs'], queryFn: () => providersApi.getCosts(), enabled: enabled && unsupported, staleTime: 60_000 })

  if (!enabled) return null

  const refresh = (
    <IconButton label="Check the balance again" onClick={() => { void refetch() }} disabled={isFetching}>
      {isFetching ? <Loader2 size={14} className="u-spin" /> : <RefreshCw size={14} />}
    </IconButton>
  )

  if (isLoading) return <div className="u-note-box u-row"><Loader2 size={14} className="u-spin" /> Checking the balance…</div>

  if (!data) {
    const kind = isError ? balanceErrorKind(error) : 'unavailable'
    return (
      <div className="u-note-box u-row" style={{ color: kind === 'rejected' ? 'var(--bad)' : 'var(--warn)' }}>
        <span className="u-grow">{isError ? balanceErrorText(error) : BALANCE_ERROR_TEXT[kind]}</span>
        {kind !== 'no_key' && refresh}
      </div>
    )
  }

  if (data.supported === false) {
    const spent = costs ? spentInEva(costs.rows, provider) : null
    return (
      <div className="u-note-box">
        <div>No balance to show: {data.reason ?? 'this provider offers no balance lookup.'}</div>
        {spent && (
          <div style={{ marginTop: 4, color: 'var(--text-2)' }}>
            Spent in EVA: {spent.partial ? 'at least ' : ''}{formatMoney(spent.amount, 'USD')}{' '}
            <span className="u-faint">(estimate from EVA's own usage records, all time{spent.partial ? '; some models have no price' : ''})</span>
          </div>
        )}
      </div>
    )
  }

  const view = describeBalance(data, isError)!
  const clock = formatClock(data.as_of)
  return (
    <div className="u-note-box">
      <div className="u-row">
        <Wallet size={14} style={{ color: TONE[view.tone] }} aria-hidden />
        <span className="u-grow u-mono" style={{ fontSize: 'var(--fs-sm)', fontWeight: 600, color: TONE[view.tone] }}>{view.headline}</span>
        {refresh}
      </div>
      {view.tone === 'low' && <div style={{ marginTop: 4, color: 'var(--bad)' }}>No usable credit: runs on this provider will fail until credit is added.</div>}
      {view.lines.map(l => <div key={l} style={{ marginTop: 3, color: 'var(--text-2)' }}>{l}</div>)}
      <div style={{ marginTop: 6, fontSize: 'var(--fs-xs)', color: view.outOfDate ? 'var(--warn)' : 'var(--text-3)' }}>
        {clock ? `As of ${clock}` : 'Time not reported'}
        {view.outOfDate ? ' - out of date: the provider could not be reached just now' : ''}
        {isError && <> · {balanceErrorText(error)}</>}
      </div>
    </div>
  )
}
