import { create } from 'zustand'
import type { PanelTab } from '@/shell/RightPanel'

// Lets a component outside the shell (the strip above the composer, a delegation line in a message) ask for a tab of the right-hand panel. The shell
// owns what is open; it reads `request` and then clears it. `n` makes two requests for the same tab two different requests.
// `delegation` is the delegation (laneKey) whose thread the Run tab shows; null = the overview.
interface PanelState {
  request: { tab: PanelTab; n: number } | null
  delegation: string | null
  open: (tab: PanelTab) => void
  /** Open the Run tab on one delegation's thread. */
  showDelegation: (key: string) => void
  selectDelegation: (key: string | null) => void
  clear: () => void
}
let n = 0
export const usePanelRequest = create<PanelState>(set => ({
  request: null,
  delegation: null,
  open: tab => set({ request: { tab, n: ++n } }),
  showDelegation: key => set({ delegation: key, request: { tab: 'run', n: ++n } }),
  selectDelegation: key => set({ delegation: key }),
  clear: () => set({ request: null }),
}))
