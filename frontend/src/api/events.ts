// B-051 — User-facing event SSE feed
// GET /events/stream?sse_token={token}
// Persistent SSE; push daemon + execution lifecycle events in real time.
//
// Read with fetch, not the native EventSource: the server's liveness signal is a comment line (": heartbeat" every 30 s), which EventSource
// never shows the page, and a connection that dies silently (a proxy that keeps the browser side open, a network that vanishes without a
// reset) never raises an error there. Checked live on 2026-12-14: after the backend connection was cut, the page stayed on the dead stream
// for good and never learned a run was waiting for approval. Here any bytes, heartbeats included, prove the feed is alive; 75 s of silence
// (two and a half heartbeats) is treated as a lost feed, like a closed one, so the caller connects again with a fresh token.

import { authApi } from './auth'
import { API_BASE } from '@/lib/constants'
import type { AppEvent } from '@/types/api'

export type { AppEvent }

/** No byte at all for this long: the feed is lost. The server sends a heartbeat every SSE_HEARTBEAT_SECONDS (30 by default); if that is ever raised above this, raise this too. */
export const FEED_SILENCE_MS = 75_000

export interface EventFeed { close: () => void }

/** Acquire an SSE token then open the event stream. `onError` is called once when the feed is lost (closed, refused, or silent); close() stops it without a call. */
export async function openEventStream(
  onEvent:      (evt: AppEvent) => void,
  onError?:     (err: Event) => void,
  /** called once the server has accepted the feed: nothing that happens from now on can be missed, so this is the moment to read what happened before */
  onOpen?:      () => void,
): Promise<EventFeed> {
  const { sse_token } = await authApi.getSseToken()
  const url = `${API_BASE}/events/stream?sse_token=${encodeURIComponent(sse_token)}`

  const eventNames: AppEvent['event'][] = [
    'daemon.completed',
    'daemon.failed',
    'daemon.triggered',
    'daemon.updated',
    'execution.completed',
    'execution.failed',
    'provider.fallback_promoted',
    'execution.awaiting_wakeup',
    'wakeup.resolved',
    'conversation.titled',
    'process.stopped',
    'process.crashed',
    'execution.awaiting_approval',
    'execution.approval_resolved',
    'execution.awaiting_plan_approval',
    'execution.plan_approval_resolved',
    'execution.awaiting_step_extension',
    'execution.awaiting_input',
    'execution.input_resolved',
    'execution.awaiting_removal',
    'execution.removal_resolved',
    'conversations.removed',
    'chat.message',
    'defaults.clash',
    'task.suggested',
    'task.suggestion_resolved',
    'execution.step_extension_resolved',
    'daemon.cancelled',
    'execution.cancelled',
    'cleanup.trash_purge_started',
    'cleanup.trash_purge_finished',
  ]

  const known = new Set<string>(eventNames)
  const ctrl = new AbortController()
  let done = false
  let timer: ReturnType<typeof setTimeout> | null = null
  const stop = () => { done = true; if (timer) clearTimeout(timer); timer = null; ctrl.abort() }
  const lost = () => { if (done) return; stop(); onError?.(new Event('error')) }
  const arm = () => { if (timer) clearTimeout(timer); timer = setTimeout(lost, FEED_SILENCE_MS) }

  // one SSE frame: "event: name", "data: ..." lines (a line starting with ":" is a comment, such as the heartbeat)
  const dispatch = (frame: string) => {
    let name = 'message'
    const data: string[] = []
    for (const line of frame.split('\n')) {
      if (line.startsWith('event:')) name = line.slice(6).trim()
      else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''))
    }
    if (!known.has(name) || data.length === 0) return
    try { onEvent(JSON.parse(data.join('\n')) as AppEvent) } catch { /* ignore malformed */ }
  }

  void (async () => {
    try {
      arm()
      const res = await fetch(url, { signal: ctrl.signal, headers: { Accept: 'text/event-stream' }, cache: 'no-store' })
      if (!res.ok || !res.body) throw new Error(`the event feed answered ${res.status}`)
      onOpen?.()
      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buf = ''
      for (;;) {
        const { done: ended, value } = await reader.read()
        if (ended) break
        arm()
        buf += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')
        for (let at = buf.indexOf('\n\n'); at >= 0; at = buf.indexOf('\n\n')) {
          const frame = buf.slice(0, at)
          buf = buf.slice(at + 2)
          dispatch(frame)
        }
      }
      lost()      // the server ended the stream
    } catch { lost() }
  })()

  return { close: stop }
}
