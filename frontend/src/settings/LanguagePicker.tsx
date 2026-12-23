import { useMemo, useState } from 'react'
import { ChevronDown, Search } from 'lucide-react'
import { LANGUAGE_LIST } from '@/components/profile/profileConstants'
import { Popover, SearchBox } from '@/ui'

/** Searchable language list. The value is the language EVA replies in (and formats dates and units for); the app's own text is English only. */
export default function LanguagePicker({ value, onChange }: { value: string | null; onChange: (v: string | null) => void }) {
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const label = LANGUAGE_LIST.find(l => l.code === value)?.label ?? value ?? ''
  const shown = useMemo(() => { const s = q.trim().toLowerCase(); return s ? LANGUAGE_LIST.filter(l => l.label.toLowerCase().includes(s) || l.code.toLowerCase().includes(s)) : LANGUAGE_LIST }, [q])

  return (
    <Popover open={open} onOpenChange={o => { setOpen(o); if (!o) setQ('') }} width={300}
      trigger={<button type="button" className="u-field u-select-trigger" aria-label="Language" style={{ minWidth: 220 }}><span className="u-trunc">{label || 'Choose a language'}</span><ChevronDown size={14} /></button>}>
      <div style={{ padding: 4 }}>
        <SearchBox icon={<Search size={14} />} placeholder="Search languages" aria-label="Search languages" value={q} onChange={e => setQ(e.target.value)} autoFocus />
      </div>
      <div style={{ maxHeight: 260, overflow: 'auto', marginTop: 4 }}>
        {shown.length === 0 && <div className="u-faint" style={{ padding: 10 }}>No language matches “{q}”</div>}
        {shown.map(l => (
          <button key={l.code} type="button" className="u-pick" aria-pressed={l.code === value} onClick={() => { onChange(l.code); setOpen(false) }}>{l.label}</button>
        ))}
      </div>
    </Popover>
  )
}
