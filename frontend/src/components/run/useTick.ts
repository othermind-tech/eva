import { useEffect, useState } from 'react'

/** The current time, refreshed every second while `enabled` (for the elapsed time of what is running). */
export function useTick(enabled: boolean): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!enabled) return
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [enabled])
  return now
}
