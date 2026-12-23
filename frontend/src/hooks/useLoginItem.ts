import { useCallback, useEffect, useState } from 'react'

/**
 * "Start EVA when I sign in to Windows" (P-24), through the desktop app's bridge (`getLoginItem` / `setLoginItem`); the backend does not store it.
 * `supported` is true only in the packaged Windows app: in a browser, in development, on another system, or in a desktop build from before the
 * bridge existed, the setting is not offered at all.
 */
export function useLoginItem() {
  const api = typeof window !== 'undefined' ? window.electronAPI : undefined
  const [state, setState] = useState<{ supported: boolean; enabled: boolean } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!api?.getLoginItem) return
    let live = true
    api.getLoginItem().then(s => { if (live) setState(s) }).catch(() => { /* the setting is simply not offered */ })
    return () => { live = false }
  }, [api])

  const set = useCallback(async (enabled: boolean) => {
    if (!api?.setLoginItem) return
    setBusy(true); setError(null)
    try {
      const next = await api.setLoginItem(enabled)
      setState(next)
      // the desktop app reads the answer back from Windows: if it differs from what was asked, say so rather than show a switch that lies
      if (next.enabled !== enabled) setError('Windows did not accept the change.')
    } catch {
      setError('The change could not be made.')
    } finally { setBusy(false) }
  }, [api])

  return { supported: !!state?.supported, enabled: !!state?.enabled, busy, error, set }
}
