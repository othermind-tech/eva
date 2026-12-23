import type { ProviderBalance } from '@/types/api'

// Turns GET /providers/{provider}/balance into what the UI shows (TR-11). Rules, from the backend's contract:
// - never add amounts in different currencies together;
// - `usable === false` is the only reason to warn; `null` means unknown and is never a warning;
// - `stale` (or a failed refresh while an earlier figure is on screen) means "out of date", not an error;
// - providers with `supported: false` have no balance: show nothing for them, never a "0".

export type BalanceTone = 'ok' | 'low' | 'unknown'

export interface BalanceView {
  headline:  string        // the short form: "$12.34", "CNY 10.00 · USD 2.00", "42% left"
  tone:      BalanceTone   // 'low' when the provider says calls will fail right now
  lines:     string[]      // the breakdown, one fact per line
  outOfDate: boolean
}

const num = (v: unknown): number | null => {
  const n = typeof v === 'string' && v.trim() !== '' ? Number(v) : v
  return typeof n === 'number' && Number.isFinite(n) ? n : null
}
const rec = (v: unknown): Record<string, unknown> | null =>
  v !== null && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : null

export function formatMoney(amount: number, currency: string | null): string {
  if (!currency) return amount.toFixed(2)
  try { return new Intl.NumberFormat(undefined, { style: 'currency', currency }).format(amount) }
  catch { return `${currency} ${amount.toFixed(2)}` }
}

export function formatWhen(iso: unknown): string | null {
  if (typeof iso !== 'string') return null
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? null : d.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

export function formatClock(iso: string | null): string | null {
  if (!iso) return null
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? null : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

function percentLine(label: string, w: unknown): { text: string; percent: number } | null {
  const o = rec(w)
  const pct = o ? num(o.remaining_percent) : null
  if (!o || pct === null) return null
  const resets = formatWhen(o.resets_at)
  return { percent: pct, text: `${label}: ${Math.round(pct)}% left${resets ? `, resets ${resets}` : ''}` }
}

export function describeBalance(b: ProviderBalance, refreshFailed = false): BalanceView | null {
  if (!b.supported) return null
  const tone: BalanceTone = b.usable === false ? 'low' : b.usable === true ? 'ok' : 'unknown'
  const outOfDate = b.stale || refreshFailed
  const d = rec(b.details)
  const lines: string[] = []
  let headline: string | null = b.available !== null ? formatMoney(b.available, b.currency) : null

  if (b.provider === 'moonshot' && d) {
    const voucher = num(d.voucher_usd), cash = num(d.cash_usd)
    if (voucher !== null || cash !== null) {
      lines.push([voucher !== null ? `Voucher ${formatMoney(voucher, 'USD')}` : null, cash !== null ? `Cash ${formatMoney(cash, 'USD')}` : null].filter(Boolean).join(' · '))
    }
    if (cash !== null && cash < 0) lines.push('The cash balance is negative: the account owes money.')
  } else if (b.provider === 'deepseek' && d) {
    const list = Array.isArray(d.balances) ? d.balances.map(rec).filter((x): x is Record<string, unknown> => x !== null) : []
    for (const row of list) {
      const cur = typeof row.currency === 'string' ? row.currency : null
      const total = num(row.total), granted = num(row.granted), topped = num(row.topped_up)
      if (total === null) continue
      const parts = [granted !== null ? `granted ${formatMoney(granted, cur)}` : null, topped !== null ? `topped up ${formatMoney(topped, cur)}` : null].filter(Boolean)
      lines.push(`${formatMoney(total, cur)}${parts.length ? ` (${parts.join(', ')})` : ''}`)
    }
    // Several currencies: `available` is null on purpose. Show each one; never a sum.
    if (headline === null && list.length > 1) {
      headline = list.map(r => { const t = num(r.total); return t === null ? null : formatMoney(t, typeof r.currency === 'string' ? r.currency : null) }).filter(Boolean).join(' · ')
    }
  } else if (b.provider === 'ollama_cloud' && d) {
    if (d.plan === 'usd') {
      const inc = num(d.included_usd), allow = num(d.allowance_usd), bought = num(d.purchased_usd)
      if (inc !== null) lines.push(`Included ${formatMoney(inc, 'USD')}${allow !== null ? ` of ${formatMoney(allow, 'USD')}` : ''}`)
      if (bought !== null) lines.push(`Purchased ${formatMoney(bought, 'USD')}`)
      const until = formatWhen(d.period_until)
      if (until) lines.push(`Included credit renews ${until}`)
    } else if (d.plan === 'legacy_percent') {
      const windows = [percentLine('Session', d.session), percentLine('Weekly', d.weekly)].filter((x): x is { text: string; percent: number } => x !== null)
      for (const w of windows) lines.push(w.text)
      const bought = num(d.purchased_usd)
      if (bought !== null && bought > 0) lines.push(`Purchased ${formatMoney(bought, 'USD')}`)
      // A percent plan has no dollar figure: the short form is the smallest window left.
      if (headline === null && windows.length) headline = `${Math.round(Math.min(...windows.map(w => w.percent)))}% left`
    }
  }

  if (headline === null) headline = '—'
  return { headline, tone, lines, outOfDate }
}

export type BalanceErrorKind = 'no_key' | 'rejected' | 'rate_limited' | 'unavailable'

// client.ts flattens every error to { status, detail } and the backend's detail is { code, provider, message }.
export function balanceErrorKind(err: unknown): BalanceErrorKind {
  const e = err as { status?: number; detail?: unknown; code?: string } | null
  const d = rec(e?.detail)
  const code = (typeof d?.code === 'string' ? d.code : e?.code) ?? ''
  if (code === 'EVA_KEY_NOT_CONFIGURED') return 'no_key'
  if (code === 'EVA_KEY_REJECTED') return 'rejected'
  if (code === 'EVA_BALANCE_RATE_LIMITED' || e?.status === 429) return 'rate_limited'
  return 'unavailable'
}

export const BALANCE_ERROR_TEXT: Record<BalanceErrorKind, string> = {
  no_key:       'Add your API key to see the balance.',
  rejected:     'The provider did not accept this key.',
  rate_limited: 'Checked too often. Try again in a minute.',
  unavailable:  'Could not read the balance from the provider just now.',
}

// How long the provider asked us to wait, from a 429's `detail.retry_after` (seconds). client.ts drops
// response headers, so the body is the only place the wait reaches the UI. Null when the provider gave none.
export function balanceRetryAfter(err: unknown): number | null {
  const d = rec((err as { detail?: unknown } | null)?.detail)
  const n = d ? num(d.retry_after) : null
  return n !== null && n > 0 ? Math.ceil(n) : null
}

const plural = (n: number, unit: string): string => `${n} ${unit}${n === 1 ? '' : 's'}`
const formatWait = (seconds: number): string =>
  seconds < 60 ? plural(seconds, 'second') : plural(Math.ceil(seconds / 60), 'minute')

// The text for a failed balance read. A rate limit names the real wait when the backend sent one.
export function balanceErrorText(err: unknown): string {
  const kind = balanceErrorKind(err)
  if (kind === 'rate_limited') {
    const wait = balanceRetryAfter(err)
    if (wait !== null) return `Checked too often. Try again in ${formatWait(wait)}.`
  }
  return BALANCE_ERROR_TEXT[kind]
}

// "Spent in EVA" for providers with no balance API. It is an estimate from EVA's own usage records, never a balance.
export function spentInEva(rows: { provider: string; total_cost_usd: number | null }[], provider: string): { amount: number; partial: boolean } | null {
  const mine = rows.filter(r => r.provider === provider)
  if (mine.length === 0) return null
  const priced = mine.filter(r => r.total_cost_usd !== null)
  if (priced.length === 0) return null
  return { amount: priced.reduce((sum, r) => sum + (r.total_cost_usd as number), 0), partial: priced.length < mine.length }
}
