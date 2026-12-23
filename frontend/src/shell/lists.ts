import { serverTime } from '@/lib/serverTime'
/* Shared helpers for the sidebar lists (chats and projects): date grouping, relative dates, filters. Same rules as the old ChatTab / ProjectsTab / FilterMenu. */

export interface FilterState {
  status: 'all' | 'active' | 'paused' | 'archived'
  lastActivity: 'all' | '1d' | '3d' | '7d' | '30d'
  sortBy: 'recency' | 'alpha' | 'created'
}
export const DEFAULT_FILTER: FilterState = { status: 'all', lastActivity: 'all', sortBy: 'recency' }

export const ACTIVITY_OPTIONS: { value: FilterState['lastActivity']; label: string }[] = [
  { value: 'all', label: 'All time' }, { value: '1d', label: 'Last 24h' }, { value: '3d', label: 'Last 3 days' },
  { value: '7d', label: 'Last 7 days' }, { value: '30d', label: 'Last 30 days' },
]
export const SORT_OPTIONS: { value: FilterState['sortBy']; label: string }[] = [
  { value: 'recency', label: 'Recent first' }, { value: 'alpha', label: 'A → Z' }, { value: 'created', label: 'Created' },
]
export const STATUS_OPTIONS: { value: FilterState['status']; label: string }[] = [
  { value: 'all', label: 'All' }, { value: 'active', label: 'Active' }, { value: 'paused', label: 'Paused' }, { value: 'archived', label: 'Archived' },
]

export const isFilterActive = (f: FilterState, withStatus: boolean) =>
  (withStatus && f.status !== 'all') || f.lastActivity !== 'all' || f.sortBy !== 'recency'

// Date.now() lives in module-level functions on purpose: written directly in a component body it is flagged as an impure call during render.
export const daysSince = (dateStr: string): number => (Date.now() - serverTime(dateStr).getTime()) / 86_400_000

export type DateGroup = 'today' | 'yesterday' | 'week' | 'older'
export const GROUP_LABELS: Record<DateGroup, string> = { today: 'Today', yesterday: 'Yesterday', week: 'Last 7 days', older: 'Older' }
export const GROUP_ORDER: DateGroup[] = ['today', 'yesterday', 'week', 'older']

export function dateGroup(dateStr: string | null | undefined): DateGroup {
  if (!dateStr) return 'older'
  const d = daysSince(dateStr)
  if (d < 1) return 'today'
  if (d < 2) return 'yesterday'
  if (d < 7) return 'week'
  return 'older'
}

export function relativeDate(dateStr: string | null | undefined): string {
  if (!dateStr) return ''
  const mins = Math.floor((Date.now() - serverTime(dateStr).getTime()) / 60_000)
  const hrs = Math.floor(mins / 60)
  const days = Math.floor(hrs / 24)
  if (mins < 1) return 'now'
  if (mins < 60) return `${mins}m`
  if (hrs < 24) return `${hrs}h`
  if (days < 30) return `${days}d`
  return `${Math.floor(days / 30)}mo`
}

const LIMITS: Record<string, number> = { '1d': 1, '3d': 3, '7d': 7, '30d': 30 }

/** Last-activity filter + sort shared by both lists. `getTime` returns the date used for "last activity". */
export function applyFilters<T>(items: T[], f: FilterState, opts: { updated: (x: T) => string; created: (x: T) => string; name: (x: T) => string }): T[] {
  let out = [...items]
  if (f.lastActivity !== 'all') {
    const max = LIMITS[f.lastActivity] ?? Infinity
    out = out.filter(x => daysSince(opts.updated(x)) <= max)
  }
  if (f.sortBy === 'alpha') out.sort((a, b) => opts.name(a).localeCompare(opts.name(b)))
  else if (f.sortBy === 'created') out.sort((a, b) => new Date(opts.created(b)).getTime() - new Date(opts.created(a)).getTime())
  return out
}
