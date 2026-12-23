import { get, post, put } from './client'
import type { DefaultItem, DefaultKind, DefaultRestoreResult } from '@/types/api'

// ORG-01: EVA's default agents, skills and MCPs. They are read-only; deleting one goes through each kind's own DELETE and it stays deleted
// through every update until it is restored here.
export const defaultsApi = {
  list:    () => get<DefaultItem[]>('/defaults'),
  /** put a default back as EVA ships it (a deleted one is installed again; the settings chosen on it are cleared). 409: a clash */
  restore: (kind: DefaultKind, name: string) => post<DefaultRestoreResult>(`/defaults/${kind}/${encodeURIComponent(name)}/restore`),
  /** a default skill's on/off switch (off: listed, never offered to the model) */
  setSkillEnabled: (name: string, enabled: boolean) => put<DefaultItem>(`/defaults/skill/${encodeURIComponent(name)}/settings`, { enabled }),
  /** bring the user's defaults in line with EVA's now (also runs on every start); deleted defaults stay deleted */
  sync:    () => post<{ installed: string[]; updated: string[]; converted: string[]; kept_as_own: string[]; clashes: string[]; retired: string[]; errors: string[] }>('/defaults/sync'),
}
