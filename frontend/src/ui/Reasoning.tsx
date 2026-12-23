import { REASONING_LEVELS, type ReasoningLevel } from '@/types/api'
import { Segmented, Switch } from './Field'

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

interface Props {
  supports_reasoning: boolean | null
  levels: string[] | null
  canDisable: boolean | null
  value: ReasoningLevel | null | undefined
  onChange: (v: ReasoningLevel | null) => void
}

/**
 * Reasoning level control (same rules as the old ReasoningControl):
 *  - model does not support reasoning: nothing is shown
 *  - 0 or 1 level: an on/off switch (a model that cannot disable reasoning shows it on and locked)
 *  - 2 or more levels: a segmented control, with "Off" unless the model cannot disable reasoning
 * Returns the control only; the caller puts it in a row with the title and help text.
 */
export function ReasoningPicker({ supports_reasoning, levels, canDisable, value, onChange }: Props) {
  if (!supports_reasoning) return null
  // A reasoning-capable model with no level data from the backend gets the full range as a safe fallback.
  const effective: string[] = levels && levels.length > 0 ? levels : REASONING_LEVELS

  if (effective.length <= 1) {
    const forced = canDisable === false
    const on = forced ? true : value != null
    return (
      <span className="u-row">
        {forced && <span className="u-faint" style={{ fontSize: 'var(--fs-xs)' }}>(required)</span>}
        <Switch label="Reasoning" checked={on} disabled={forced} onCheckedChange={() => { if (!forced) onChange(on ? null : ((effective[0] as ReasoningLevel | undefined) ?? 'medium')) }} />
      </span>
    )
  }

  const options: { value: string; label: string }[] = [
    ...(canDisable !== false ? [{ value: 'off', label: 'Off' }] : []),
    ...effective.map(l => ({ value: l, label: cap(l) })),
  ]
  return (
    <Segmented
      label="Reasoning level"
      value={value ?? 'off'}
      onChange={v => onChange(v === 'off' ? null : (v as ReasoningLevel))}
      options={options}
    />
  )
}
