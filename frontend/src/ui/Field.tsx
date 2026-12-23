import { forwardRef, useId, type CSSProperties, type InputHTMLAttributes, type ReactNode, type TextareaHTMLAttributes } from 'react'
import * as RSwitch from '@radix-ui/react-switch'
import * as RSelect from '@radix-ui/react-select'
import { Check, ChevronDown } from 'lucide-react'
import { cn } from '@/lib/utils'

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(function Input({ className, ...p }, ref) {
  return <input ref={ref} className={cn('u-field', className)} {...p} />
})

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(function Textarea({ className, ...p }, ref) {
  return <textarea ref={ref} className={cn('u-field', className)} {...p} />
})

/** Search box: an icon and an input in one frame (sidebar search, lists). */
export function SearchBox({ icon, className, ...p }: InputHTMLAttributes<HTMLInputElement> & { icon: ReactNode }) {
  return (
    <label className={cn('u-search', className)}>
      {icon}
      <input {...p} />
    </label>
  )
}

interface SwitchProps { checked: boolean; onCheckedChange: (v: boolean) => void; label: string; disabled?: boolean }
export function Switch({ checked, onCheckedChange, label, disabled }: SwitchProps) {
  return <RSwitch.Root className="u-switch" checked={checked} onCheckedChange={onCheckedChange} aria-label={label} disabled={disabled} />
}

interface SegmentedProps<T extends string> { value: T; onChange: (v: T) => void; options: { value: T; label: ReactNode }[]; label: string
  /** Spread the options over the whole width of the row (each gets an equal share, text centred) instead of packing them at the left. For a control that sits alone on a full-width row. */
  fill?: boolean }
export function Segmented<T extends string>({ value, onChange, options, label, fill }: SegmentedProps<T>) {
  return (
    <div className={fill ? 'u-seg u-fill' : 'u-seg'} role="group" aria-label={label}>
      {options.map(o => (
        <button key={o.value} type="button" aria-pressed={value === o.value} onClick={() => onChange(o.value)}>{o.label}</button>
      ))}
    </div>
  )
}

const hintStyle: CSSProperties = { marginLeft: 'auto', fontSize: 'var(--fs-xs)' }

interface SelectProps {
  value: string
  onValueChange: (v: string) => void
  options: { value: string; label: ReactNode; hint?: ReactNode }[]
  label: string
  placeholder?: string
  disabled?: boolean
  className?: string
}
export function Select({ value, onValueChange, options, label, placeholder, disabled, className }: SelectProps) {
  return (
    <RSelect.Root value={value} onValueChange={onValueChange} disabled={disabled}>
      <RSelect.Trigger className={cn('u-field u-select-trigger', className)} aria-label={label}>
        <RSelect.Value placeholder={placeholder} />
        <RSelect.Icon><ChevronDown size={14} /></RSelect.Icon>
      </RSelect.Trigger>
      <RSelect.Portal>
        <RSelect.Content className="u-pop-rt u-select-content" position="popper" sideOffset={4}>
          <RSelect.Viewport>
            {options.map(o => (
              <RSelect.Item key={o.value} value={o.value} className="u-select-item">
                <RSelect.ItemText>{o.label}</RSelect.ItemText>
                {o.hint && <span className="u-faint" style={hintStyle}>{o.hint}</span>}
                <RSelect.ItemIndicator><Check size={14} /></RSelect.ItemIndicator>
              </RSelect.Item>
            ))}
          </RSelect.Viewport>
        </RSelect.Content>
      </RSelect.Portal>
    </RSelect.Root>
  )
}

/** One labelled setting: title, helper text, optional scope badge, and the control on the right (below the text on narrow windows). */
interface RowProps { title: ReactNode; help?: ReactNode; scope?: string; control?: ReactNode; block?: boolean; children?: ReactNode; /** Anchor for Settings search ("jump to this row"). */ rowId?: string }
export function SettingRow({ title, help, scope, control, block, children, rowId }: RowProps) {
  const id = useId()
  return (
    <div className={cn('u-srow', block && 'u-block')} role="group" aria-labelledby={id} data-row={rowId}>
      <div>
        <div className="u-lbl" id={id}>{title}{scope && <span className="u-badge u-scope">{scope}</span>}</div>
        {help && <div className="u-help">{help}</div>}
      </div>
      {control && <div className="u-ctl">{control}</div>}
      {children}
    </div>
  )
}
