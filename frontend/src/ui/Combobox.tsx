import { useMemo, useState } from 'react'
import { Check, ChevronDown, Loader2, Search } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Popover } from './Overlay'
import { SearchBox } from './Field'

export interface ComboOption { value: string; label: string; /** small tag at the right (native, local, price…) */ meta?: string }

/** A picker with a search box (providers, models). Replaces the old SearchableSelect: same options shape, same behaviour. */
export function Combobox({ value, onChange, options, placeholder = 'Select…', loading, disabled, label, className }: {
  value: string
  onChange: (v: string) => void
  options: ComboOption[]
  placeholder?: string
  loading?: boolean
  disabled?: boolean
  label: string
  className?: string
}) {
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const current = options.find(o => o.value === value)
  const shown = useMemo(() => { const s = q.trim().toLowerCase(); return s ? options.filter(o => o.label.toLowerCase().includes(s) || o.value.toLowerCase().includes(s)) : options }, [q, options])

  return (
    <Popover open={open && !disabled} onOpenChange={o => { setOpen(o); if (!o) setQ('') }} width={320}
      trigger={
        <button type="button" disabled={disabled} aria-label={label} className={cn('u-field u-select-trigger', className)} style={{ minWidth: 200, width: '100%' }}>
          <span className={cn('u-trunc', !current && 'u-faint')}>{current?.label ?? (value || placeholder)}</span>
          {loading ? <Loader2 size={14} className="u-spin" /> : <ChevronDown size={14} />}
        </button>
      }>
      <div style={{ padding: 4 }}>
        <SearchBox icon={<Search size={14} />} placeholder="Search" aria-label={`Search ${label}`} value={q} onChange={e => setQ(e.target.value)} autoFocus />
      </div>
      <div style={{ maxHeight: 280, overflow: 'auto', marginTop: 4 }} role="listbox" aria-label={label}>
        {shown.length === 0 && <div className="u-faint" style={{ padding: 10, fontSize: 'var(--fs-sm)' }}>{loading ? 'Loading…' : 'Nothing matches'}</div>}
        {shown.map(o => (
          <button key={o.value} type="button" role="option" aria-selected={o.value === value} className="u-pick" aria-pressed={o.value === value}
            onClick={() => { onChange(o.value); setOpen(false); setQ('') }}>
            <span className="u-grow u-trunc">{o.label}</span>
            {o.meta && <span className="u-badge">{o.meta}</span>}
            {o.value === value && <Check size={14} aria-hidden />}
          </button>
        ))}
      </div>
    </Popover>
  )
}
