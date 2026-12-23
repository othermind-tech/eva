import { authApi } from '@/api/auth'
import { SSE_ENDPOINT } from '@/lib/constants'
import { useAuthStore } from '@/store/authStore'
import type { SSEApprovalRequired } from '@/types/api'

// A daemon run has no chat window, but the backend keeps what the run wrote in a buffer and replays it from the start to
// whoever opens `GET /eva_response?conversation_id=<daemon id>` (for a daemon run the "conversation" is the daemon itself,
// and the stream follows its latest run). A run that waits for approval has put one `approval_required` chunk there per
// question it asked, so a card can be built for a run that started waiting long before the user looked.
//
// The chunks are never removed: a second question adds a second chunk and an answered one stays. Whoever calls this knows from
// the running list that the run is still waiting, and passes the token the event feed gave (the live question's) when it has
// it. Without a token the LAST chunk is taken, once the stream has been quiet for a moment.

const OVERALL_MS = 8_000
const QUIET_MS = 1_200

/** The question a daemon run is waiting on, or null when there is none (answered, timed out, or the stream gave nothing). */
export async function readPendingApproval(
  conversationId: string,
  opts: { token?: string; overallMs?: number } = {},
): Promise<SSEApprovalRequired | null> {
  const { sse_token } = await authApi.getSseToken()
  const accessToken = useAuthStore.getState().token
  const controller = new AbortController()
  const overall = setTimeout(() => controller.abort(), opts.overallMs ?? OVERALL_MS)
  let quiet: ReturnType<typeof setTimeout> | null = null
  let last: SSEApprovalRequired | null = null
  try {
    const res = await fetch(`${SSE_ENDPOINT(conversationId)}&sse_token=${encodeURIComponent(sse_token)}`, {
      signal: controller.signal,
      headers: { Accept: 'text/event-stream', 'Cache-Control': 'no-cache', ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}) },
    })
    if (!res.ok || !res.body) return null
    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    let data: string[] = []
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split('\n')
      buffer = lines.pop() ?? ''
      for (const line of lines) {
        if (line === '' || line === '\r') {
          if (data.length > 0) {
            const chunk = parse(data.join('\n'))
            data = []
            if (chunk) {
              if (opts.token) { if (chunk.approval_token === opts.token) return chunk }
              else {
                last = chunk
                if (quiet) clearTimeout(quiet)
                quiet = setTimeout(() => controller.abort(), QUIET_MS)   // nothing newer is coming: use what we have
              }
            }
          }
        } else if (line.startsWith('data:')) {
          data.push(line.slice(5).trim())
        }
      }
    }
  } catch (err) {
    if (!(err instanceof Error && err.name === 'AbortError')) throw err
  } finally {
    clearTimeout(overall)
    if (quiet) clearTimeout(quiet)
    controller.abort()
  }
  return opts.token ? null : last
}

function parse(raw: string): SSEApprovalRequired | null {
  try {
    const evt = JSON.parse(raw) as { type?: string }
    return evt.type === 'approval_required' ? (evt as SSEApprovalRequired) : null
  } catch { return null }
}
