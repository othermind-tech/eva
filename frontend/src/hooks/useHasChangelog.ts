import { useEffect, useState } from 'react'
import { CHANGELOG_URL, PRIVACY_URL, docExists } from '@/lib/changelog'

/** True once the build is known to ship the document; false while unknown and when it is missing, so no entry flashes up and vanishes. */
function useDocExists(path: string): boolean {
  const [has, setHas] = useState(false)
  useEffect(() => { let live = true; void docExists(path).then(v => { if (live) setHas(v) }); return () => { live = false } }, [path])
  return has
}

export const useHasChangelog = (): boolean => useDocExists(CHANGELOG_URL)
export const useHasPrivacyPolicy = (): boolean => useDocExists(PRIVACY_URL)
