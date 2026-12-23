import { useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { HardDrive } from 'lucide-react'
import { storageApi } from '@/api/storage'
import { formatBytes } from '@/lib/utils'
import { useChatStore } from '@/store/chatStore'
import { useAlerts } from '@/ui'
import type { DiskInfo } from '@/types/api'

// H-01: below the floor EVA refuses to start a write, so the user hears of it before something fails. The numbers come with the storage
// measurements, which walk the disk (the backend asked: not on a timer). So: ONE measurement after sign-in, and after that whatever the
// storage screens measure anyway (their Refresh clears the card once space is freed).

const ID = 'low-disk'

/** Raise or clear the low-disk card from any answer that carries the disk's numbers. */
export function syncDiskAlert(disk: DiskInfo | undefined): void {
  if (!disk) return
  const { raise, resolve } = useAlerts.getState()
  if (!disk.below_floor) { resolve(ID); return }
  raise({
    id: ID, tone: 'bad', icon: HardDrive, group: 'problem', sticky: true,
    title: 'This computer is low on disk space.',
    text: `Only ${formatBytes(disk.free_bytes)} is free. EVA needs at least ${formatBytes(disk.floor_bytes)} free, and will not start uploads, file tools or shell commands until then. Please clean up the disk before progressing.`,
    actions: [{ label: 'Open storage', primary: true, onClick: () => useChatStore.getState().setViewStorage() }],
  })
}

/** The one measurement after sign-in, once the server answers. Mount once in the app frame. A failed one says nothing. */
export function useStartupDiskCheck(serverReady: boolean): void {
  const { data } = useQuery({
    queryKey: ['startup-disk-check'],
    queryFn: async () => (await storageApi.account()).disk,
    enabled: serverReady,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: false,
  })
  useEffect(() => { syncDiskAlert(data) }, [data])
}
