import { SlidersHorizontal } from 'lucide-react'
import { IconButton, Popover, Select } from '@/ui'
import { ACTIVITY_OPTIONS, SORT_OPTIONS, STATUS_OPTIONS, type FilterState } from './lists'

/** Filter button for the sidebar lists. Same three filters as before: status (projects only), last activity, sort. */
export default function FilterPopover({ filters, onChange, active, withStatus, label }: {
  filters: FilterState
  onChange: (f: FilterState) => void
  active: boolean
  withStatus: boolean
  label: string
}) {
  return (
    <Popover
      trigger={<IconButton label={label} pressed={active}><SlidersHorizontal size={15} /></IconButton>}
      align="end"
      width={260}
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10, padding: 6 }}>
        {withStatus && (
          <label className="u-col" style={{ gap: 4 }}>
            <span className="u-faint" style={{ fontSize: 'var(--fs-xs)' }}>Status</span>
            <Select label="Status" value={filters.status} onValueChange={v => onChange({ ...filters, status: v as FilterState['status'] })} options={STATUS_OPTIONS} />
          </label>
        )}
        <label className="u-col" style={{ gap: 4 }}>
          <span className="u-faint" style={{ fontSize: 'var(--fs-xs)' }}>Last activity</span>
          <Select label="Last activity" value={filters.lastActivity} onValueChange={v => onChange({ ...filters, lastActivity: v as FilterState['lastActivity'] })} options={ACTIVITY_OPTIONS} />
        </label>
        <label className="u-col" style={{ gap: 4 }}>
          <span className="u-faint" style={{ fontSize: 'var(--fs-xs)' }}>Sort by</span>
          <Select label="Sort by" value={filters.sortBy} onValueChange={v => onChange({ ...filters, sortBy: v as FilterState['sortBy'] })} options={SORT_OPTIONS} />
        </label>
      </div>
    </Popover>
  )
}
