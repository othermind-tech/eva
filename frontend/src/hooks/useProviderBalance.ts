import { useEffect, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { providersApi } from '@/api/tools'
import { useChatStore } from '@/store/chatStore'
import { useSessionStore } from '@/store/sessionStore'

// The backend caches a balance for a minute (and Ollama Cloud allows 10 reads a minute per user), so one
// minute is also the most often the UI asks. Everything that shows a balance shares this one query per
// provider, so the chat header, the banner and the Providers page never trigger separate requests.
export const BALANCE_STALE_MS = 60_000

// `enabled` is false for providers with no key (the backend would answer 424) and for local providers.
// On a failed refresh TanStack keeps the earlier `data`, which callers mark as out of date.
export function useProviderBalance(provider: string | null | undefined, enabled = true) {
  return useQuery({
    queryKey:  ['balance', provider],
    queryFn:   () => providersApi.getBalance(provider!),
    enabled:   !!provider && enabled,
    staleTime: BALANCE_STALE_MS,
    refetchOnWindowFocus: false,
    retry: false,
  })
}

// A run spends credit, so look again when one finishes. `stale: true` keeps this to at most once a minute.
// Mount once at the app root, next to useSessionAutoSave.
export function useBalanceAutoRefresh(): void {
  const isStreaming = useChatStore(s => s.isStreaming)
  const provider    = useSessionStore(s => s.config.provider)
  const queryClient = useQueryClient()
  const wasStreaming = useRef(false)

  useEffect(() => {
    if (wasStreaming.current && !isStreaming && provider) {
      void queryClient.refetchQueries({ queryKey: ['balance', provider], stale: true })
    }
    wasStreaming.current = isStreaming
  }, [isStreaming, provider, queryClient])
}
