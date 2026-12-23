import { create } from 'zustand'
import type { ApprovalScope } from '@/types/api'

// What the event feed told us about a daemon run that is waiting for the user's answer (`execution.awaiting_approval`).
// The running list (`GET /executions/running`) says WHICH runs wait; this adds the details only the event carries: the tool, the
// token, when the wait ends and why it asks. A run found waiting after a restart has no entry here (the prompt itself is
// read from the stream when the user opens it), so every reader treats an entry as optional.

export interface DaemonWait {
  executionId:    string
  conversationId: string      // for a daemon run: the daemon's own id, which is the id of its stream
  daemonName:     string | null
  /** 'daemon' or 'subagent_background': a background helper asks after its chat run has ended, and only the event feed and the running list say so. */
  mode?:          string | null
  toolName:       string
  scope:          ApprovalScope
  token:          string
  expiresAt:      number | null   // epoch seconds
  note:           string | null
}

interface DaemonWaitState {
  waits:  Record<string, DaemonWait>
  add:    (w: DaemonWait) => void
  remove: (executionId: string) => void
}

export const useDaemonWaits = create<DaemonWaitState>((set) => ({
  waits: {},
  add:    (w) => set(s => ({ waits: { ...s.waits, [w.executionId]: w } })),
  remove: (id) => set(s => {
    if (!(id in s.waits)) return s
    const { [id]: _gone, ...rest } = s.waits
    void _gone
    return { waits: rest }
  }),
}))
