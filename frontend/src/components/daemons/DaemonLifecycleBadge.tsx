import type { DaemonLifecycleStatus } from '@/types/api'

export default function DaemonLifecycleBadge({ status }: { status: DaemonLifecycleStatus | undefined }) {
  if (!status) return null
  const cfg: Record<DaemonLifecycleStatus, { bg: string; color: string; label: string; border: string }> = {
    idle:               { bg: 'var(--surface-3)',          color: 'var(--text-3)',   label: 'Idle',            border: 'var(--border)' },
    running:            { bg: 'color-mix(in srgb, var(--accent) 12%, transparent)',        color: 'var(--accent)',  label: '● Running',       border: 'color-mix(in srgb, var(--accent) 25%, transparent)' },
    paused:             { bg: 'color-mix(in srgb, var(--warn) 10%, transparent)',        color: 'var(--warn)',        label: '⏸ Paused',       border: 'color-mix(in srgb, var(--warn) 25%, transparent)' },
    retrying:           { bg: 'color-mix(in srgb, var(--warn) 10%, transparent)',        color: 'var(--warn)',        label: '↻ Retrying',      border: 'color-mix(in srgb, var(--warn) 25%, transparent)' },
    permanently_failed: { bg: 'color-mix(in srgb, var(--bad) 10%, transparent)',        color: 'var(--bad)',       label: '✕ Failed',        border: 'color-mix(in srgb, var(--bad) 25%, transparent)' },
    project_paused:     { bg: 'color-mix(in srgb, var(--warn) 12%, transparent)',       color: 'var(--warn)',        label: '⊘ Project Paused', border: 'color-mix(in srgb, var(--warn) 30%, transparent)' },
  }
  const c = cfg[status]
  return (
    <span style={{ fontSize: 'var(--fs-xs)', fontWeight: 600, padding: '2px 6px', borderRadius: '999px', background: c.bg, color: c.color, border: `1px solid ${c.border}`, flexShrink: 0, whiteSpace: 'nowrap' }}>
      {c.label}
    </span>
  )
}
