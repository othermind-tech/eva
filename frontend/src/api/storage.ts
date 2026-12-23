import { del, get, post } from './client'
import type {
  AccountStorage, ProjectStorage, CleanupRun, CleanupScan, CleanupSelection, ClearPreview, ClearRequest, ClearResult, Trash, TrashItem,
} from '@/types/api'

// H-01 storage (read-only measurements, plus clearing scratch files and restore points) and P-21 the cleaner and its trash.
// `GET /storage` and `POST /cleanup/scan` walk the disk: call them when a screen opens or on a button, never on a timer.
export const storageApi = {
  account: () => get<AccountStorage>('/storage'),
  project: (projectId: string) => get<ProjectStorage>(`/projects/${encodeURIComponent(projectId)}/storage`),

  /** Preview first, then confirm: the same body, plus `confirm: true`. Deletes for good. */
  clearPreview: (body: ClearRequest) => post<ClearPreview>('/storage/clear-preview', body),
  clear: (body: ClearRequest) => post<ClearResult>('/storage/clear', { ...body, confirm: true }),

  scan: (categories?: string[]) => post<CleanupScan>('/cleanup/scan', categories ? { categories } : {}),
  run: (selections: CleanupSelection[]) => post<CleanupRun>('/cleanup/run', { selections, confirm: true }),

  trash: () => get<Trash>('/cleanup/trash'),
  restore: (itemId: string) => post<TrashItem>('/cleanup/trash/restore', { item_id: itemId }),
  removeFromTrash: (itemId: string) => del<{ removed: boolean; item_id: string; bytes: number }>(`/cleanup/trash/${encodeURIComponent(itemId)}`),
  emptyTrash: () => del<{ removed_items: number; bytes: number; failed: number }>('/cleanup/trash'),
}
