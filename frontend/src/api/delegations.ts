import { get, post } from './client'
import type { DelegationListApi, DelegationListQuery, DelegationThreadApi } from '@/types/api'

// What a subagent did, kept after the run (backend, 2026-12-02): one row per delegation, and its thread (model steps, tool calls and results,
// errors, its checklist). The same shapes exist for a daemon run. The list answers `record_available: false` when nothing was recorded.
// The list is paged: `limit` (1-200, default 100) and `before` (the previous page's `next_before`); `status` filters (comma-separated).
// `status=running` reads no delegation files, so it can be asked every few seconds.
export const delegationsApi = {
  list: (conversationId: string, q: DelegationListQuery = {}) => get<DelegationListApi>(`/conversations/${conversationId}/delegations`, { params: q }),
  thread: (conversationId: string, laneId: string) => get<DelegationThreadApi>(`/conversations/${conversationId}/delegations/${encodeURIComponent(laneId)}`),

  /** Stop one delegation (200 `cancelling`; 404 not yours; 409 it is not running). The parent run continues with a cancelled result. */
  cancel: (conversationId: string, laneId: string, reason?: string) =>
    post<{ lane_id: string; parent_call_id: string | null; status: string }>(`/conversations/${conversationId}/delegations/${encodeURIComponent(laneId)}/cancel`, reason ? { reason } : undefined),

  daemonList: (daemon: string, runId: string) => get<DelegationListApi>(`/daemons/${encodeURIComponent(daemon)}/runs/${encodeURIComponent(runId)}/delegations`),
  daemonThread: (daemon: string, runId: string, laneId: string) =>
    get<DelegationThreadApi>(`/daemons/${encodeURIComponent(daemon)}/runs/${encodeURIComponent(runId)}/delegations/${encodeURIComponent(laneId)}`),
}
