import { forwardRef, useState, type ButtonHTMLAttributes, type HTMLAttributes, type ReactNode } from 'react'
import * as RTabs from '@radix-ui/react-tabs'
import { ChevronDown } from 'lucide-react'
import { cn } from '@/lib/utils'

type Tone = 'ok' | 'warn' | 'bad' | 'accent'

export const Badge = ({ tone, scope, className, ...p }: HTMLAttributes<HTMLSpanElement> & { tone?: Tone; scope?: boolean }) => (
  <span className={cn('u-badge', tone && `u-${tone}`, scope && 'u-scope', className)} {...p} />
)

interface ChipProps extends ButtonHTMLAttributes<HTMLButtonElement> { accent?: boolean; expanded?: boolean }
export const Chip = forwardRef<HTMLButtonElement, ChipProps>(function Chip({ accent, expanded, className, type = 'button', ...p }, ref) {
  return <button ref={ref} type={type} aria-expanded={expanded} className={cn('u-chip', accent && 'u-accent', className)} {...p} />
})

export const Kbd = ({ children }: { children: ReactNode }) => <span className="u-kbd">{children}</span>

export const StatusDot = ({ tone }: { tone?: 'ok' | 'warn' | 'bad' }) => <span className={cn('u-dot', tone && `u-${tone}`)} aria-hidden />

export const Card = ({ className, ...p }: HTMLAttributes<HTMLDivElement>) => <div className={cn('u-card', className)} {...p} />

export const List = ({ className, ...p }: HTMLAttributes<HTMLDivElement>) => <div className={cn('u-list', className)} {...p} />
export function ListRow({ onClick, children, className }: { onClick?: () => void; children: ReactNode; className?: string }) {
  return onClick
    ? <button type="button" className={cn('u-list-row u-click', className)} onClick={onClick} style={{ width: '100%', textAlign: 'left' }}>{children}</button>
    : <div className={cn('u-list-row', className)}>{children}</div>
}

/* ---------------------------------------------------------------- Tabs (underline style) */
interface TabsProps { value: string; onValueChange: (v: string) => void; tabs: { value: string; label: ReactNode; count?: number }[]; children?: ReactNode; label: string }
export function Tabs({ value, onValueChange, tabs, children, label }: TabsProps) {
  return (
    <RTabs.Root value={value} onValueChange={onValueChange}>
      <RTabs.List className="u-tabs" aria-label={label}>
        {tabs.map(t => (
          <RTabs.Trigger key={t.value} value={t.value}>
            {t.label}{t.count != null && <span className="u-count">{t.count}</span>}
          </RTabs.Trigger>
        ))}
      </RTabs.List>
      {children}
    </RTabs.Root>
  )
}
export const TabPanel = RTabs.Content

/* ---------------------------------------------------------------- Collapsible group */
interface CollapsibleProps { title: ReactNode; count?: number; defaultOpen?: boolean; children: ReactNode }
export function Collapsible({ title, count, defaultOpen = true, children }: CollapsibleProps) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <section>
      <button type="button" className="u-collapse-h" aria-expanded={open} onClick={() => setOpen(o => !o)}>
        <ChevronDown size={14} className="u-chev" aria-hidden />
        <span>{title}{count != null && <> · {count}</>}</span>
      </button>
      {open && <div>{children}</div>}
    </section>
  )
}

/* ---------------------------------------------------------------- Empty state */
export function EmptyState({ icon, title, children }: { icon?: ReactNode; title: ReactNode; children?: ReactNode }) {
  return (
    <div className="u-pempty">
      {icon}
      <div style={{ fontWeight: 600, color: 'var(--text)' }}>{title}</div>
      {children && <div>{children}</div>}
    </div>
  )
}
