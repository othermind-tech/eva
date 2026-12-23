import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { BarChart2, Loader2, RefreshCw, XCircle } from 'lucide-react'
import { metricsApi, type UsageRangeParams } from '@/api/metrics'
import { providersApi } from '@/api/tools'
import type { ProviderCostRow, ProviderListItem, UsageSummary } from '@/types/api'
import { Button, Card, EmptyState, IconButton, Input, Segmented } from '@/ui'
import { Page, SectionTitle } from '../Page'

type RangeKey = '7d' | '30d' | '90d' | 'all' | 'custom'
const RANGES: { value: RangeKey; label: string }[] = [{ value: '7d', label: '7d' }, { value: '30d', label: '30d' }, { value: '90d', label: '90d' }, { value: 'all', label: 'All' }, { value: 'custom', label: 'Custom' }]
const WINDOW: Record<RangeKey, string> = { '7d': '7d window', '30d': '30d window', '90d': '90d window', all: 'All time', custom: 'Custom range' }

const toDateStr = (offset = 0) => new Date(Date.now() - offset * 86_400_000).toISOString().split('T')[0]

/** Params for GET /metrics/usage: ISO datetime strings. */
function metricsParams(range: RangeKey, start: string, end: string): UsageRangeParams {
  if (range === 'all') return {}
  if (range === 'custom') {
    const p: UsageRangeParams = {}
    if (start) p.start = new Date(start).toISOString()
    if (end) p.end = new Date(end + 'T23:59:59.999Z').toISOString()
    return p
  }
  return { start: new Date(Date.now() - parseInt(range, 10) * 86_400_000).toISOString() }
}

/** Params for GET /providers/costs: date strings (YYYY-MM-DD). */
function costParams(range: RangeKey, start: string, end: string, provider: string) {
  const p: { provider?: string; from_date?: string; to_date?: string } = {}
  if (provider) p.provider = provider
  if (range === 'all') return p
  if (range === 'custom') { if (start) p.from_date = start; if (end) p.to_date = end; return p }
  p.from_date = new Date(Date.now() - parseInt(range, 10) * 86_400_000).toISOString().split('T')[0]
  return p
}

function tokens(n: number | null | undefined): string {
  const v = n ?? 0
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}K`
  return String(v)
}
function cost(n: number | null | undefined): string {
  const v = n ?? 0
  if (v === 0) return '–'
  if (v < 0.001) return '< $0.001'
  return `$${v.toFixed(4)}`
}

function Stat({ label, value, title }: { label: string; value: string; title?: string }) {
  return <Card className="u-stat" title={title}><div className="u-lbl">{label}</div><div className="u-val">{value}</div></Card>
}

function CostRow({ row }: { row: ProviderCostRow }) {
  const out = row.total_tokens > 0 ? Math.round((row.total_completion_tokens / row.total_tokens) * 100) : 0
  return (
    <div className="u-list-row" style={{ flexDirection: 'column', alignItems: 'stretch', gap: 8 }}>
      <div className="u-row" style={{ alignItems: 'flex-start' }}>
        <div className="u-grow">
          <div className="u-t u-trunc">{row.model}</div>
          <div className="u-d">{row.provider} · {row.total_executions} run{row.total_executions !== 1 ? 's' : ''}</div>
        </div>
        <div style={{ textAlign: 'right' }}><div className="u-mono" style={{ fontWeight: 600 }}>{cost(row.total_cost_usd)}</div><div className="u-mono u-faint">{tokens(row.total_tokens)} tok</div></div>
      </div>
      <div className="u-bar" aria-hidden><span style={{ width: `${100 - out}%` }} /></div>
      <div className="u-row u-faint" style={{ justifyContent: 'space-between', fontSize: 'var(--fs-xs)' }}><span>in: {tokens(row.total_prompt_tokens)}</span><span>out: {tokens(row.total_completion_tokens)}</span></div>
    </div>
  )
}

/** Settings > Usage and cost: tokens, cost and runs for a time range, overall and by provider and model. */
export default function UsagePage() {
  const [range, setRange] = useState<RangeKey>('all')
  const [provider, setProvider] = useState('')
  const [customStart, setCustomStart] = useState(toDateStr(30))
  const [customEnd, setCustomEnd] = useState(toDateStr(0))
  const [appliedStart, setAppliedStart] = useState('')
  const [appliedEnd, setAppliedEnd] = useState('')
  const ready = range !== 'custom' || (!!appliedStart && !!appliedEnd)
  const mParams = useMemo(() => metricsParams(range, appliedStart, appliedEnd), [range, appliedStart, appliedEnd])
  const cParams = useMemo(() => costParams(range, appliedStart, appliedEnd, provider), [range, appliedStart, appliedEnd, provider])

  const { data: providerList } = useQuery<ProviderListItem[]>({ queryKey: ['providers', 'list'], queryFn: () => providersApi.list(), staleTime: 5 * 60_000 })
  const { data: metrics, isLoading: mLoading, isFetching: mFetching, isError: mError, refetch: refetchM } = useQuery<UsageSummary>({
    queryKey: ['metrics', 'usage', range, appliedStart, appliedEnd],
    queryFn: () => (range === 'all' ? metricsApi.summary() : metricsApi.usage(mParams)), staleTime: 60_000, retry: 1, enabled: ready,
  })
  const { data: costs, isLoading: cLoading, isFetching: cFetching, isError: cError, refetch: refetchC } = useQuery({
    queryKey: ['provider-costs', range, appliedStart, appliedEnd, provider],
    queryFn: () => providersApi.getCosts(cParams), staleTime: 60_000, retry: 1, enabled: ready,
  })

  const total = metrics ? (metrics.prompt_tokens ?? 0) + (metrics.completion_tokens ?? 0) : 0
  const avg = metrics && metrics.execution_count > 0 ? Math.round(total / metrics.execution_count) : 0
  const empty = !mLoading && !mError && metrics && metrics.execution_count === 0
  const promptPct = total > 0 ? Math.round(((metrics?.prompt_tokens ?? 0) / total) * 100) : 0
  const subtitle = range === 'custom' && appliedStart && appliedEnd ? `${appliedStart} → ${appliedEnd}` : `${WINDOW[range]} · ending today`

  return (
    <Page title="Usage and cost" lead={subtitle}>
      <div className="u-toolbar">
        <Segmented label="Time range" value={range} onChange={setRange} options={RANGES} />
        <select className="u-field" aria-label="Provider filter" value={provider} onChange={e => setProvider(e.target.value)} style={{ minWidth: 0 }}>
          <option value="">All providers</option>
          {(providerList ?? []).map(p => <option key={p.provider} value={p.provider}>{p.display_name}</option>)}
        </select>
        <span className="u-grow" />
        <IconButton label="Refresh" onClick={() => { void refetchM(); void refetchC() }} disabled={mFetching || cFetching}><RefreshCw size={15} className={mFetching || cFetching ? 'u-spin' : ''} /></IconButton>
      </div>

      {range === 'custom' && (
        <div className="u-toolbar">
          <label className="u-row u-faint">From <Input type="date" value={customStart} max={customEnd} onChange={e => setCustomStart(e.target.value)} style={{ minWidth: 0 }} /></label>
          <label className="u-row u-faint">To <Input type="date" value={customEnd} min={customStart} onChange={e => setCustomEnd(e.target.value)} style={{ minWidth: 0 }} /></label>
          <Button onClick={() => { setAppliedStart(customStart); setAppliedEnd(customEnd) }}>Apply</Button>
          {appliedStart && appliedEnd && <span className="u-faint">Showing {appliedStart} → {appliedEnd}</span>}
        </div>
      )}

      {mLoading && <div className="u-row u-faint" style={{ margin: '16px 0' }}><Loader2 size={14} className="u-spin" /> Loading…</div>}
      {mError && <p className="u-row" style={{ color: 'var(--bad)' }} role="alert"><XCircle size={14} /> Failed to load metrics. Ensure the backend is running.</p>}
      {empty && <EmptyState icon={<BarChart2 />} title="No usage data yet">Send a message to start tracking token usage and costs.</EmptyState>}

      {metrics && !empty && (
        <>
          <div className="u-grid" style={{ marginTop: 12 }}>
            <Stat label="Total tokens" value={tokens(total)} />
            <Stat label="Total cost" value={metrics.cost_is_partial && metrics.total_cost_usd != null ? `${cost(metrics.total_cost_usd)}+` : cost(metrics.total_cost_usd)}
              title={metrics.cost_is_partial ? 'At least this much: some executions in this range have no known price (subscription, local, or unpriced models).' : undefined} />
            <Stat label="Executions" value={String(metrics.execution_count)} />
            <Stat label="Avg / Exec" value={avg > 0 ? tokens(avg) : '–'} />
          </div>

          <SectionTitle>Token breakdown</SectionTitle>
          <Card style={{ marginTop: 8 }}>
            <div className="u-bar" aria-hidden><span style={{ width: `${promptPct}%` }} /></div>
            <div className="u-row" style={{ gap: 20, marginTop: 10, flexWrap: 'wrap' }}>
              <span><span className="u-faint">Prompt</span> <b className="u-mono">{tokens(metrics.prompt_tokens ?? 0)}</b></span>
              <span><span className="u-faint">Completion</span> <b className="u-mono">{tokens(metrics.completion_tokens ?? 0)}</b></span>
              {(metrics.cached_tokens ?? 0) > 0 && (
                <span title="Part of the prompt tokens served from the provider's prompt cache (billed at a discount)">
                  <span className="u-faint">Cached</span> <b className="u-mono">{tokens(metrics.cached_tokens ?? 0)}</b>{' '}
                  <span className="u-faint">of prompt{(metrics.prompt_tokens ?? 0) > 0 ? ` (${Math.round(((metrics.cached_tokens ?? 0) / (metrics.prompt_tokens ?? 1)) * 100)}%)` : ''}</span>
                </span>
              )}
            </div>
          </Card>

          <SectionTitle>By provider · model{costs && <> — {costs.rows.length} {costs.rows.length === 1 ? 'entry' : 'entries'}{costs.grand_total_cost_usd != null && <> · ${costs.grand_total_cost_usd.toFixed(4)} total</>}</>}</SectionTitle>
          {cLoading && <div className="u-row u-faint" style={{ margin: '8px 0' }}><Loader2 size={14} className="u-spin" /> Loading breakdown…</div>}
          {cError && <p className="u-row" style={{ color: 'var(--bad)' }} role="alert"><XCircle size={14} /> Failed to load provider breakdown.</p>}
          {costs && costs.rows.length === 0 && !cLoading && <p className="u-faint">No breakdown data for the selected filters.</p>}
          {costs && costs.rows.length > 0 && <div className="u-list" style={{ marginTop: 8 }}>{costs.rows.map((r, i) => <CostRow key={`${r.provider}-${r.model}-${i}`} row={r} />)}</div>}
          <p className="u-faint" style={{ fontSize: 'var(--fs-xs)', marginTop: 14 }}>Cost estimates are informational only. Actual billing depends on your provider contracts.</p>
        </>
      )}
    </Page>
  )
}
