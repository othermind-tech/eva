import { useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { providersApi } from '@/api/tools'
import { useSessionStore } from '@/store/sessionStore'
import { ALWAYS_ON_DEFAULT_LEVEL, snapReasoningLevel } from '@/lib/reasoning'
import type { ReasoningLevel } from '@/types/api'

// Keeps the session's reasoning level one the selected model actually offers, and tells the user when
// it had to change it. Without this, switching (for example) from a model with reasoning Off to Kimi,
// which always reasons and offers only low / high / xhigh, left the picker on a level it does not list
// until two server round trips had corrected it, and the server's warnings were never shown.
//
// Mount once at the app root, next to useSessionAutoSave. It shares the ['capabilities', provider, model]
// query with MessageInput, SessionPanel and ProvidersTabContent, so it adds no extra request.
export function useReasoningGuard(): void {
  const provider    = useSessionStore(s => s.config.provider)
  const model       = useSessionStore(s => s.config.model)
  const reasoning   = useSessionStore(s => s.config.reasoning)
  const setConfig   = useSessionStore(s => s.setConfig)
  const addNotices  = useSessionStore(s => s.addNotices)
  const clearNotices = useSessionStore(s => s.clearNotices)

  const { data: caps } = useQuery({
    queryKey: ['capabilities', provider, model],
    queryFn:  () => providersApi.getCapabilities(provider!, model!),
    enabled:  !!(provider && model),
    staleTime: 5 * 60_000,
  })

  // A different model makes any earlier message about the old one irrelevant.
  useEffect(() => { clearNotices() }, [provider, model, clearNotices])

  useEffect(() => {
    if (!caps || caps.supports_reasoning !== true) return
    const levels = caps.reasoning_levels
    if (!levels || levels.length === 0) return        // no level data: leave it to the server

    if (reasoning == null) {
      if (caps.reasoning_can_disable !== false) return  // Off is a valid choice for this model
      const to = snapReasoningLevel(ALWAYS_ON_DEFAULT_LEVEL, levels)
      setConfig({ reasoning: to as ReasoningLevel })
      addNotices([`${model} always reasons, so Off is not available. Using "${to}".`])
      return
    }

    if (!levels.includes(reasoning)) {
      const to = snapReasoningLevel(reasoning, levels)
      setConfig({ reasoning: to as ReasoningLevel })
      addNotices([`${model} does not offer the "${reasoning}" reasoning level. Using "${to}".`])
    }
  }, [caps, reasoning, model, setConfig, addNotices])
}
