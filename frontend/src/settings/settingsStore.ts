import { create } from 'zustand'

export type SettingsCategory = 'account' | 'usage' | 'appearance' | 'models' | 'keys' | 'behaviour' | 'permissions' | 'memory' | 'about'

interface SettingsState {
  open: boolean
  category: SettingsCategory
  /** Narrow windows show the category list first and the page second. */
  detail: boolean
  /** A row to scroll to and flash after opening (from search). */
  focusRow: string | null
  /** Settings > API keys opens with this provider selected (from every "API key needed" banner and card). */
  keyProvider: string | null
  openSettings: (category?: SettingsCategory, opts?: { keyProvider?: string | null; row?: string | null }) => void
  close: () => void
  setCategory: (c: SettingsCategory) => void
  setDetail: (d: boolean) => void
  clearFocusRow: () => void
}

export const useSettings = create<SettingsState>(set => ({
  open: false,
  category: 'account',
  detail: false,
  focusRow: null,
  keyProvider: null,
  openSettings: (category = 'account', opts) => set(s => ({ open: true, category, detail: true, focusRow: opts?.row ?? null, keyProvider: opts?.keyProvider ?? (category === 'keys' ? s.keyProvider : null) })),
  close: () => set({ open: false, detail: false, focusRow: null }),
  setCategory: c => set({ category: c, detail: true, focusRow: null }),
  setDetail: d => set({ detail: d }),
  clearFocusRow: () => set({ focusRow: null }),
}))

// Development only (removed from production builds): lets a test script open a Settings page directly.
if (import.meta.env.DEV) (window as unknown as { __evaSettings?: typeof useSettings }).__evaSettings = useSettings
