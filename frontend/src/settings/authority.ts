/* Allowed-authority helpers (moved from the old SessionPanel unchanged): the setting stores a list of allowed risk levels; the control picks the highest one. */
const ALL = ['read_only', 'mutating', 'destructive']

export function parseAuthorities(v?: string | string[]): string[] {
  if (!v) return ALL
  if (Array.isArray(v)) return v
  const parts = v.split(',').map(s => s.trim()).filter(Boolean)
  return parts.length > 0 ? parts : ALL
}

/** The highest permitted level, for the single-choice control. */
export function getMaxAuthority(v?: string | string[]): string {
  const arr = parseAuthorities(v)
  if (arr.includes('destructive')) return 'destructive'
  if (arr.includes('mutating')) return 'mutating'
  return 'read_only'
}

/** Expand the chosen highest level back to the cumulative allowed set. */
export function maxAuthorityToValue(max: string): string {
  if (max === 'destructive') return 'read_only,mutating,destructive'
  if (max === 'mutating') return 'read_only,mutating'
  return 'read_only'
}
