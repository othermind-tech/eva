import { get, post, patch, del } from './client'
import type {
  SessionConfig, SessionResponse, PreviewEndpointsResponse, SessionPermissions, SessionPermissionsUpdate,
  SessionPermissionsUpdateResult,
} from '@/types/api'

export const sessionApi = {
  // S-13 / S-17 — the permission settings, with the read-only built-in protected list
  getPermissions: () =>
    get<SessionPermissions>('/session/permissions'),

  // Saves only the fields sent. 422 carries a message to show when a field is invalid (for example a bad
  // protected-path pattern).
  updatePermissions: (body: SessionPermissionsUpdate) =>
    patch<SessionPermissionsUpdateResult>('/session/permissions', body),

  // Read full current session config (B-006) — use on app startup to hydrate UI
  getSession: () =>
    get<SessionResponse>('/session'),

  setSession: (config: SessionConfig) =>
    post<SessionResponse>('/set-session', config),

  // CDP-embedded preview pane — called by Electron's main process (via IPC
  // round-trip through the renderer, which already holds the auth token)
  // once its CDP relay is up/torn down. See core/mcp/preview_registry.py.
  registerPreviewEndpoint: (name: string, cdpEndpoint: string) =>
    post<{ status: string }>('/session/preview-endpoints', { name, cdp_endpoint: cdpEndpoint }),

  unregisterPreviewEndpoint: (name: string) =>
    del<{ status: string }>(`/session/preview-endpoints/${encodeURIComponent(name)}`),

  listPreviewEndpoints: () =>
    get<PreviewEndpointsResponse>('/session/preview-endpoints'),
}
