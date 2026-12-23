import client, { del, get } from './client'
import type { DaemonScriptList } from '@/types/api'

// P-05a — the saved scripts that script-mode daemons run. Uploading and replacing are not built yet (settled later); an agent saves scripts with `script_save`.
export const daemonScriptsApi = {
  list: () => get<DaemonScriptList>('/daemon-scripts'),

  /** The script's text (plain text, not JSON). */
  content: (name: string): Promise<string> =>
    client.get<string>(`/daemon-scripts/${encodeURIComponent(name)}/content`, { responseType: 'text', transformResponse: r => r }).then(r => r.data),

  /** 409 (with the daemon names in `detail`) while a daemon uses it. */
  remove: (name: string) => del<{ deleted: boolean; name: string }>(`/daemon-scripts/${encodeURIComponent(name)}`),
}
