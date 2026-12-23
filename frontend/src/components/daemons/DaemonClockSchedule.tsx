import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { daemonsApi } from '@/api/daemons'
import { useDebounced } from '@/hooks/useDebounced'
import { serverTime } from '@/lib/serverTime'

// A daemon that runs at clock times: "every day at 09:00", "weekdays at 08:30". The screen writes a 5-field cron line (`schedule_cron`) and
// the backend explains it back in words and lists the next times (`POST /daemons/schedule/preview`), so what is saved is what is shown.
// Presets cover the usual cases; Custom is a plain form (time, days, months) that writes the line too; the line itself can still be edited.
// The least allowed gap is one hour; a time missed while EVA was closed runs once when EVA starts (up to 7 days back).

type Kind = 'hourly' | 'daily' | 'weekdays' | 'weekly' | 'monthly' | 'custom'
const KINDS: { id: Kind; label: string }[] = [
  { id: 'hourly', label: 'Hourly' }, { id: 'daily', label: 'Daily' }, { id: 'weekdays', label: 'Weekdays' },
  { id: 'weekly', label: 'Weekly' }, { id: 'monthly', label: 'Monthly' }, { id: 'custom', label: 'Custom' },
]
// Monday first; the number is the cron day (0 = Sunday)
const WEEK: [number, string][] = [[1, 'Mon'], [2, 'Tue'], [3, 'Wed'], [4, 'Thu'], [5, 'Fri'], [6, 'Sat'], [0, 'Sun']]
const DAYS: [string, string][] = [['1', 'Monday'], ['2', 'Tuesday'], ['3', 'Wednesday'], ['4', 'Thursday'], ['5', 'Friday'], ['6', 'Saturday'], ['0', 'Sunday']]
const MONTH_DAYS: [string, string][] = [...Array.from({ length: 28 }, (_, i): [string, string] => [String(i + 1), String(i + 1)]), ['L', 'Last day']]
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const HOUR_STEPS = [1, 2, 3, 4, 6, 8, 12]

/** The Custom form: one time (or every N hours), on which days, in which months. */
interface Builder {
  every: 'time' | 'hours'
  hour: number; minute: number; step: number
  days: 'every' | 'week' | 'month'
  dows: number[]; doms: string[]      // doms: '1'..'31' or 'L'
  months: number[]                    // 1..12; empty = every month
}
const DEFAULT_BUILDER: Builder = { every: 'time', hour: 9, minute: 0, step: 6, days: 'every', dows: [1, 2, 3, 4, 5], doms: ['1'], months: [] }

interface Parts { kind: Kind; minute: number; hour: number; dow: string; dom: string; custom: string; b: Builder; raw: boolean }

const WEEK_ORDER = [1, 2, 3, 4, 5, 6, 0]
/** [1,2,3,4,5] → "1-5", [6,0] → "6,0": runs of three or more become a range (Sunday stays a 0). */
function listDays(dows: number[]): string {
  const on = WEEK_ORDER.filter(d => dows.includes(d))
  if (on.length === 0 || on.length === 7) return '*'
  const out: string[] = []
  for (let i = 0; i < on.length;) {
    let j = i
    while (j + 1 < on.length && on[j + 1] === on[j] + 1 && on[j + 1] !== 0) j++
    out.push(j - i >= 2 ? `${on[i]}-${on[j]}` : on.slice(i, j + 1).join(','))
    i = j + 1
  }
  return out.join(',')
}

function fromBuilder(b: Builder): string {
  const hour = b.every === 'hours' ? (b.step === 1 ? '*' : `*/${b.step}`) : String(b.hour)
  const dom = b.days === 'month' && b.doms.length > 0 ? [...b.doms].sort((x, y) => (x === 'L' ? 99 : Number(x)) - (y === 'L' ? 99 : Number(y))).join(',') : '*'
  const month = b.months.length > 0 && b.months.length < 12 ? [...b.months].sort((x, y) => x - y).join(',') : '*'
  const dow = b.days === 'week' ? listDays(b.dows) : '*'
  return `${b.minute} ${hour} ${dom} ${month} ${dow}`
}

/** The form for a line it can show; null for anything else (that stays a typed line). */
function toBuilder(cron: string): Builder | null {
  const f = cron.trim().split(/\s+/)
  if (f.length !== 5) return null
  const num = (s: string, lo: number, hi: number) => (/^\d+$/.test(s) && Number(s) >= lo && Number(s) <= hi ? Number(s) : null)
  const minute = num(f[0], 0, 59)
  if (minute === null) return null
  const b: Builder = { ...DEFAULT_BUILDER, minute, months: [] }
  const step = /^\*\/(\d+)$/.exec(f[1])
  if (f[1] === '*') { b.every = 'hours'; b.step = 1 }
  else if (step && HOUR_STEPS.includes(Number(step[1]))) { b.every = 'hours'; b.step = Number(step[1]) }
  else { const h = num(f[1], 0, 23); if (h === null) return null; b.hour = h }
  if (f[2] !== '*' && f[4] !== '*') return null
  if (f[2] !== '*') {
    const items = f[2].split(',')
    if (!items.every(x => x === 'L' || num(x, 1, 31) !== null)) return null
    b.days = 'month'; b.doms = items
  } else if (f[4] !== '*') {
    const set: number[] = []
    for (const part of f[4].split(',')) {
      const r = /^(\d)-(\d)$/.exec(part)
      if (r) { for (let d = Number(r[1]); d <= Number(r[2]); d++) set.push(d % 7) }
      else if (/^\d$/.test(part)) set.push(Number(part) % 7)
      else return null
    }
    b.days = 'week'; b.dows = [...new Set(set)]
  }
  if (f[3] !== '*') {
    const ms = f[3].split(',').map(x => num(x, 1, 12))
    if (ms.some(x => x === null)) return null
    b.months = ms as number[]
  }
  return b
}

function buildCron(p: Parts): string {
  switch (p.kind) {
    case 'hourly':   return `${p.minute} * * * *`
    case 'daily':    return `${p.minute} ${p.hour} * * *`
    case 'weekdays': return `${p.minute} ${p.hour} * * 1-5`
    case 'weekly':   return `${p.minute} ${p.hour} * * ${p.dow}`
    case 'monthly':  return `${p.minute} ${p.hour} ${p.dom} * *`
    default:         return p.raw ? p.custom : fromBuilder(p.b)
  }
}

/** A saved line the presets can write is shown as that preset; anything else is Custom (a form if it fits one, else the typed line). */
function parseCron(cron: string): Parts {
  const base: Parts = { kind: 'daily', minute: 0, hour: 9, dow: '1', dom: '1', custom: cron, b: DEFAULT_BUILDER, raw: false }
  const f = cron.trim().split(/\s+/)
  const num = (s: string, max: number) => (/^\d+$/.test(s) && Number(s) <= max ? Number(s) : null)
  if (f.length === 5) {
    const m = num(f[0], 59), h = num(f[1], 23)
    if (m !== null && f[1] === '*' && f[2] === '*' && f[3] === '*' && f[4] === '*') return { ...base, kind: 'hourly', minute: m }
    if (m !== null && h !== null && f[3] === '*') {
      if (f[2] === '*' && f[4] === '*') return { ...base, kind: 'daily', minute: m, hour: h }
      if (f[2] === '*' && f[4] === '1-5') return { ...base, kind: 'weekdays', minute: m, hour: h }
      if (f[2] === '*' && /^[0-6]$/.test(f[4])) return { ...base, kind: 'weekly', minute: m, hour: h, dow: f[4] }
      if (f[4] === '*' && (f[2] === 'L' || (num(f[2], 28) ?? 0) >= 1)) return { ...base, kind: 'monthly', minute: m, hour: h, dom: f[2] }
    }
  }
  const b = toBuilder(cron)
  return { ...base, kind: 'custom', b: b ?? DEFAULT_BUILDER, raw: b === null }
}

// Lines a user can start from when typing the cron line
const EXAMPLES: { label: string; cron: string }[] = [
  { label: 'Weekdays at 08:30', cron: '30 8 * * 1-5' },
  { label: 'Every 6 hours', cron: '0 */6 * * *' },
  { label: '1st and 15th at 09:00', cron: '0 9 1,15 * *' },
  { label: 'Last day of the month', cron: '0 9 L * *' },
]

const pad = (n: number) => String(n).padStart(2, '0')
const chip = (on: boolean): React.CSSProperties => ({
  background: on ? 'var(--accent-bg)' : 'var(--surface-2)', border: '1px solid var(--border)', color: on ? 'var(--accent)' : 'var(--text-3)',
})
const toggle = <T,>(list: T[], v: T): T[] => (list.includes(v) ? list.filter(x => x !== v) : [...list, v])
const BROWSER_ZONE = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone } catch { return '' } })()
const ZONES: string[] = (() => { try { return (Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf?.('timeZone') ?? [] } catch { return [] } })()

export default function DaemonClockSchedule({ cron, timezone, onChange, onProblem }: {
  cron: string
  timezone: string
  onChange: (cron: string, timezone: string) => void
  /** why the line cannot be saved (the backend's words, or what is still missing), or null */
  onProblem: (problem: string | null) => void
}) {
  const [parts, setParts] = useState<Parts>(() => parseCron(cron))
  // the latest value, so two changes before the next render (a quick double click) are both kept
  const latest = useRef(parts)
  const update = (next: Partial<Parts>) => { const p = { ...latest.current, ...next }; latest.current = p; setParts(p); onChange(buildCron(p), timezone) }
  const setB = (patch: Partial<Builder> | ((b: Builder) => Partial<Builder>)) =>
    update({ b: { ...latest.current.b, ...(typeof patch === 'function' ? patch(latest.current.b) : patch) } })
  /** Custom starts from the line that is set now, as a form if it fits one */
  const toCustom = () => {
    const cur = latest.current
    const now = buildCron(cur)
    const b = toBuilder(now)
    update({ kind: 'custom', custom: now, b: b ?? cur.b, raw: b === null && cur.kind !== 'custom' ? true : cur.raw })
  }

  const dc = useDebounced(cron.trim(), 350)
  const dz = useDebounced(timezone.trim(), 350)
  const { data, isFetching, isError, refetch } = useQuery({
    queryKey: ['daemon-schedule-preview', dc, dz],
    queryFn: () => daemonsApi.previewSchedule({ schedule_cron: dc, schedule_timezone: dz || undefined, count: 3 }),
    enabled: !!dc,
    staleTime: 60_000,
    retry: 1,     // a backend that does not answer is said so soon
  })
  // the answer for what is typed now (an invalid line comes back without a `schedule_cron`, so the key is what ties them)
  const settled = data && dc === cron.trim() && dz === timezone.trim() ? data : null
  const b = parts.b
  const missing = parts.kind === 'custom' && !parts.raw
    ? (b.days === 'week' && b.dows.length === 0 ? 'Choose at least one day of the week.'
      : b.days === 'month' && b.doms.length === 0 ? 'Choose at least one day of the month.' : null)
    : null
  const problem = missing ?? (settled && !settled.valid ? (settled.error ?? 'This schedule cannot be saved.') : null)
  useEffect(() => { onProblem(problem) }, [problem, onProblem])

  const time = `${pad(parts.hour)}:${pad(parts.minute)}`
  const setTime = (v: string) => { const [h, m] = v.split(':').map(Number); if (Number.isFinite(h) && Number.isFinite(m)) update({ hour: h, minute: m }) }
  const bTime = `${pad(b.hour)}:${pad(b.minute)}`
  const setBTime = (v: string) => { const [h, m] = v.split(':').map(Number); if (Number.isFinite(h) && Number.isFinite(m)) setB({ hour: h, minute: m }) }
  const zone = settled?.schedule_timezone
  const at = (iso: string) => serverTime(iso).toLocaleString([], { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', ...(zone ? { timeZone: zone } : {}) })
  const muted = { color: 'var(--text-3)' }

  return (
    <div className="flex flex-col gap-2 mt-2">
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="How often">
        {KINDS.map(k => (
          <button key={k.id} type="button" aria-pressed={parts.kind === k.id} className="text-xs px-2.5 py-1 rounded-lg transition-colors" style={chip(parts.kind === k.id)}
            onClick={() => (k.id === 'custom' ? toCustom() : update({ kind: k.id }))}>{k.label}</button>
        ))}
      </div>

      {parts.kind !== 'custom' && (
        <div className="flex flex-wrap items-center gap-2 text-xs" style={muted}>
          {parts.kind === 'hourly' && (<>
            <span>At minute</span>
            <input type="number" min={0} max={59} className="form-input" style={{ width: 70 }} aria-label="Minute" value={parts.minute}
              onChange={e => update({ minute: Math.min(59, Math.max(0, Number(e.target.value) || 0)) })} />
            <span>of every hour</span>
          </>)}
          {parts.kind === 'weekly' && (
            <select className="form-input" style={{ width: 130 }} aria-label="Day of the week" value={parts.dow} onChange={e => update({ dow: e.target.value })}>
              {DAYS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
          )}
          {parts.kind === 'monthly' && (<>
            <span>On day</span>
            <select className="form-input" style={{ width: 100 }} aria-label="Day of the month" value={parts.dom} onChange={e => update({ dom: e.target.value })}>
              {MONTH_DAYS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
          </>)}
          {(parts.kind === 'daily' || parts.kind === 'weekdays' || parts.kind === 'weekly' || parts.kind === 'monthly') && (<>
            <span>at</span>
            <input type="time" className="form-input" style={{ width: 135 }} aria-label="Time" value={time} onChange={e => setTime(e.target.value)} />
          </>)}
        </div>
      )}

      {/* Custom: a plain form (time, days, months) that writes the line */}
      {parts.kind === 'custom' && !parts.raw && (
        <div className="flex flex-col gap-2 text-xs" style={muted}>
          <div className="flex flex-wrap items-center gap-2">
            <span style={{ width: 52 }}>Run</span>
            <select className="form-input" style={{ width: 150 }} aria-label="Run" value={b.every} onChange={e => setB({ every: e.target.value as Builder['every'] })}>
              <option value="time">At a time of day</option>
              <option value="hours">Every few hours</option>
            </select>
            {b.every === 'time' ? (
              <input type="time" className="form-input" style={{ width: 135 }} aria-label="Time" value={bTime} onChange={e => setBTime(e.target.value)} />
            ) : (<>
              <select className="form-input" style={{ width: 80 }} aria-label="Hours between runs" value={b.step} onChange={e => setB({ step: Number(e.target.value) })}>
                {HOUR_STEPS.map(n => <option key={n} value={n}>{n === 1 ? 'hour' : `${n} hours`}</option>)}
              </select>
              <span>at minute</span>
              <input type="number" min={0} max={59} className="form-input" style={{ width: 70 }} aria-label="Minute" value={b.minute}
                onChange={e => setB({ minute: Math.min(59, Math.max(0, Number(e.target.value) || 0)) })} />
            </>)}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <span style={{ width: 52 }}>On</span>
            <select className="form-input" style={{ width: 180 }} aria-label="Which days" value={b.days} onChange={e => setB({ days: e.target.value as Builder['days'] })}>
              <option value="every">Every day</option>
              <option value="week">Days of the week</option>
              <option value="month">Days of the month</option>
            </select>
          </div>
          {b.days === 'week' && (
            <div className="flex flex-wrap gap-1.5" role="group" aria-label="Days of the week" style={{ marginLeft: 60 }}>
              {WEEK.map(([n, l]) => (
                <button key={n} type="button" aria-pressed={b.dows.includes(n)} className="text-xs px-2.5 py-1 rounded-lg transition-colors" style={chip(b.dows.includes(n))}
                  onClick={() => setB(cur => ({ dows: toggle(cur.dows, n) }))}>{l}</button>
              ))}
            </div>
          )}
          {b.days === 'month' && (
            <div className="flex flex-wrap gap-1" role="group" aria-label="Days of the month" style={{ marginLeft: 60 }}>
              {MONTH_DAYS.map(([v, l]) => (
                <button key={v} type="button" aria-pressed={b.doms.includes(v)} className="text-xs py-1 rounded-lg transition-colors"
                  style={{ ...chip(b.doms.includes(v)), minWidth: v === 'L' ? 70 : 32, padding: v === 'L' ? '4px 8px' : '4px 0' }}
                  onClick={() => setB(cur => ({ doms: toggle(cur.doms, v) }))}>{l}</button>
              ))}
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <span style={{ width: 52 }}>In</span>
            <select className="form-input" style={{ width: 180 }} aria-label="Which months" value={b.months.length === 0 ? 'every' : 'some'}
              onChange={e => setB({ months: e.target.value === 'every' ? [] : [new Date().getMonth() + 1] })}>
              <option value="every">Every month</option>
              <option value="some">Only some months</option>
            </select>
          </div>
          {b.months.length > 0 && (
            <div className="flex flex-wrap gap-1.5" role="group" aria-label="Months" style={{ marginLeft: 60 }}>
              {MONTHS.map((l, i) => (
                <button key={l} type="button" aria-pressed={b.months.includes(i + 1)} className="text-xs px-2.5 py-1 rounded-lg transition-colors" style={chip(b.months.includes(i + 1))}
                  onClick={() => setB(cur => ({ months: toggle(cur.months, i + 1) }))}>{l}</button>
              ))}
            </div>
          )}
          <button type="button" className="text-xs self-start underline" style={muted} onClick={() => update({ raw: true, custom: fromBuilder(b) })}>Edit as a cron line</button>
        </div>
      )}

      {/* Custom, typed: for a line the form cannot show */}
      {parts.kind === 'custom' && parts.raw && (
        <div className="flex flex-col gap-1.5 text-xs" style={muted}>
          <input type="text" className="form-input" style={{ width: 200, fontFamily: 'var(--font-mono)' }} aria-label="Cron line" placeholder="0 9 * * 1-5" value={parts.custom}
            onChange={e => update({ custom: e.target.value })} />
          <p>
            A line has five fields, separated by spaces: <b className="u-mono" style={{ color: 'var(--text-2)' }}>minute hour day-of-month month day-of-week</b>.
            A <b className="u-mono" style={{ color: 'var(--text-2)' }}>*</b> means every. Hours use the 24-hour clock; weekdays are 1 (Monday) to 7 (Sunday), so
            {' '}<span className="u-mono" style={{ color: 'var(--text-2)' }}>1-5</span> is Monday to Friday; <span className="u-mono" style={{ color: 'var(--text-2)' }}>*/6</span> is every 6th, and
            {' '}<span className="u-mono" style={{ color: 'var(--text-2)' }}>1,15</span> is the 1st and the 15th. With both a day of month and a day of week set, either one matches.
          </p>
          <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Example lines">
            <span>Try:</span>
            {EXAMPLES.map(x => (
              <button key={x.cron} type="button" className="text-xs px-2 py-0.5 rounded-lg transition-colors" style={chip(parts.custom.trim() === x.cron)}
                title={x.cron} onClick={() => update({ custom: x.cron })}>{x.label}</button>
            ))}
          </div>
          {toBuilder(parts.custom) && (
            <button type="button" className="text-xs self-start underline" style={muted} onClick={() => update({ raw: false, b: toBuilder(parts.custom) ?? parts.b })}>Use the form</button>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 text-xs" style={muted}>
        <span>Time zone</span>
        <input type="text" list="eva-zones" className="form-input" style={{ width: 280 }} aria-label="Time zone" placeholder={`This computer (${BROWSER_ZONE || 'its own zone'})`}
          value={timezone} onChange={e => onChange(cron, e.target.value)} />
        <datalist id="eva-zones">{ZONES.map(z => <option key={z} value={z} />)}</datalist>
      </div>

      <div role="status" className="flex flex-col gap-0.5 text-xs" style={{ color: problem ? 'var(--bad)' : 'var(--text-2)' }}>
        {isFetching && !settled && !missing && <span className="flex items-center gap-1.5" style={muted}><Loader2 size={11} className="u-spin" aria-hidden /> Checking the schedule…</span>}
        {problem && <span>{problem}</span>}
        {isError && !settled && !missing && (
          <span className="flex flex-wrap items-center gap-2">
            Could not check this schedule. Check the connection, then
            <button type="button" className="text-xs px-2 py-0.5 rounded-lg" style={chip(false)} onClick={() => { void refetch() }}>Try again</button>
          </span>
        )}
        {settled?.valid && !missing && (<>
          <span>{settled.text}</span>
          {settled.next_runs.length > 0 && <span style={muted}>Next: {settled.next_runs.map(at).join(' · ')}</span>}
        </>)}
      </div>
      <p className="text-xs" style={muted}>
        At most once an hour. It may start up to 2 minutes after the time. If EVA is closed at the time, the run happens once when EVA starts (up to 7 days later).
      </p>
    </div>
  )
}
