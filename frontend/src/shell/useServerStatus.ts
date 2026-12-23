import { useEffect, useRef, useState } from 'react'
import { ServerOff } from 'lucide-react'
import { healthApi } from '@/api/health'
import { HEALTH_CHECK_INTERVAL_MS } from '@/lib/constants'
import { useChatStore } from '@/store/chatStore'
import { useAlerts } from '@/ui'

export type ServerState = 'connecting' | 'ok' | 'down'

/** While the backend is unreachable, check again this often so the locked card clears soon after it comes back. */
const RETRY_WHILE_DOWN_MS = 5_000

/**
 * Backend status for the whole app (mount once, in the app frame).
 * - Runs the same health check the old rail ran, every HEALTH_CHECK_INTERVAL_MS (faster while the backend is down).
 * - Raises the locked "backend unreachable" card when the check fails or when any request reported the backend unreachable (chatStore.workerDown),
 *   and clears both by itself as soon as the check succeeds again.
 */
export function useServerStatus(): ServerState {
  const [state, setState] = useState<ServerState>('connecting')
  const workerDown = useChatStore(s => s.workerDown)
  const setWorkerDown = useChatStore(s => s.setWorkerDown)
  const setLocked = useAlerts(s => s.setLocked)
  const checkNow = useRef<() => void>(() => {})

  // Poll loop
  useEffect(() => {
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const run = async () => {
      let next: ServerState
      try {
        const { status } = await healthApi.checkReady()
        next = status === 'ready' ? 'ok' : 'down'
      } catch {
        next = 'down'
      }
      if (cancelled) return
      setState(next)
      timer = setTimeout(run, next === 'down' ? RETRY_WHILE_DOWN_MS : HEALTH_CHECK_INTERVAL_MS)
    }
    checkNow.current = () => { if (timer) clearTimeout(timer); void run() }
    void run()
    return () => { cancelled = true; if (timer) clearTimeout(timer) }
  }, [])

  // A request that failed as "unreachable" asks for an immediate re-check instead of waiting for the next poll.
  useEffect(() => { if (workerDown) checkNow.current() }, [workerDown])

  // Keep the locked card and the old workerDown flag in step with the real state.
  useEffect(() => {
    if (state === 'ok') {
      if (workerDown) setWorkerDown(false)
      setLocked(null)
    } else if (state === 'down') {
      setLocked({
        id: 'backend', tone: 'bad', icon: ServerOff,
        title: 'EVA’s backend is unreachable.',
        text: 'Check that the backend service is running.',
      })
    }
  }, [state, workerDown, setWorkerDown, setLocked])

  return state
}
