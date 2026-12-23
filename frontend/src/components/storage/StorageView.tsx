import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { storageApi } from '@/api/storage'
import { TabPanel, Tabs } from '@/ui'
import CleanupPanel from './CleanupPanel'
import StorageOverview from './StorageOverview'
import TrashPanel from './TrashPanel'

// Storage and cleanup (account menu): where the space goes (H-01), the cleaner (P-21) and its trash. Three tabs; each loads only when it is opened
// (the measurements walk the disk).
export default function StorageView() {
  const [tab, setTab] = useState('overview')
  // the count on the Trash tab; the list itself is asked again whenever the tab opens
  const { data: trash } = useQuery({ queryKey: ['cleanup-trash'], queryFn: storageApi.trash, staleTime: 30_000 })
  return (
    <div className="u-view">
      <div className="u-page">
        <h1>Storage and cleanup</h1>
        <p className="u-help">See where EVA’s space goes, remove what you no longer need, and put back what the cleaner moved to the trash.</p>
        <Tabs label="Storage and cleanup" value={tab} onValueChange={setTab}
          tabs={[{ value: 'overview', label: 'Overview' }, { value: 'clean', label: 'Clean up' }, { value: 'trash', label: 'Trash', count: trash?.items.length }]}>
          <TabPanel value="overview">{tab === 'overview' && <StorageOverview />}</TabPanel>
          <TabPanel value="clean">{tab === 'clean' && <CleanupPanel />}</TabPanel>
          <TabPanel value="trash">{tab === 'trash' && <TrashPanel />}</TabPanel>
        </Tabs>
      </div>
    </div>
  )
}
