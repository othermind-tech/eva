import { useEffect } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Clock, Wallet } from 'lucide-react'
import { chatApi } from '@/api/chat'
import { providersApi } from '@/api/tools'
import { useChatStore } from '@/store/chatStore'
import { useSessionStore } from '@/store/sessionStore'
import { useProviderBalance } from '@/hooks/useProviderBalance'
import { ceilingBase, keepGoingLabel } from '@/lib/stepLimit'
import { useSettings } from '@/settings/settingsStore'
import { useAlerts } from '@/ui'
import type { APIError } from '@/types/api'

/**
 * Feeds the alert store from the places that used to draw their own amber bars:
 *  - the step-limit question (was StepLimitBanner), a decision: Stop or Continue, settled when the run answers;
 *  - "this provider has no credit" (was BalanceBanner), a problem: it clears itself when credit is back or another provider is chosen.
 * Mount once in the app frame. The backend-unreachable card is raised by useServerStatus; the project-rules notice by the project page.
 */
export function useAlertSources() {
  const raise = useAlerts(s => s.raise)
  const resolve = useAlerts(s => s.resolve)

  // ── step limit ────────────────────────────────────────────────────────────────
  const gate = useChatStore(s => s.stepLimitGate)
  const clearStepLimitGate = useChatStore(s => s.clearStepLimitGate)
  const event = gate.status === 'active' ? gate.event : null
  const { mutate: extend } = useMutation({
    mutationFn: (answer: 'continue' | 'stop' | 'keep_going') => chatApi.extendExecution(event!.execution_id, {
      decision: answer === 'stop' ? 'stop' : 'continue', step_extension_token: event!.step_extension_token,
      ...(answer === 'keep_going' ? { keep_going: true } : {}),
    }),
    onSuccess: clearStepLimitGate,
    onError: (e: unknown) => {
      // The gate already timed out on the server (expired token): expected, not a bug. Say so briefly, then let it go.
      if ((e as APIError)?.status === 404) {
        raise({ id: 'steplimit', tone: 'warn', icon: Clock, group: 'decision', title: 'This request already timed out.' }, { toast: false })
        setTimeout(clearStepLimitGate, 2000)
      }
      // Any other error: the question stays up so the user can try again.
    },
  })
  useEffect(() => {
    if (!event) { resolve('steplimit'); return }
    raise({
      id: 'steplimit', tone: 'warn', icon: Clock, group: 'decision', desktop: true,
      // at the safety ceiling the ordinary numbers mean nothing: say how many tool calls the task has made, and drop the extensions count
      title: event.ceiling ? `Safety limit reached (${event.tool_calls_total ?? event.tool_call_ceiling} tool calls).` : `Step limit reached (${event.steps_used}/${event.max_steps}).`,
      text: event.ceiling
        ? `EVA has made ${event.tool_calls_total ?? event.tool_call_ceiling} tool calls in this task, the most it will make without checking with you. Allow more?`
        : `EVA has used all ${event.max_steps} steps for this part of the task. Allow more? (${event.extensions_used} of ${event.extensions_max} extensions used)`,
      actions: [
        { label: 'Stop here', onClick: () => extend('stop') },
        { label: 'Allow more', onClick: () => extend('continue'), primary: true },
        // P-32: carry on past the limit for the rest of this task, without asking again (the safety ceiling of 300 tool calls still ends it)
        // at the ceiling it means another full ceiling's worth of calls, so it says how many
        { label: keepGoingLabel(ceilingBase(event)), onClick: () => extend('keep_going') },
      ],
    })
  }, [event, raise, resolve, extend])

  // ── no credit on the provider in use ──────────────────────────────────────────
  const provider = useSessionStore(s => s.config.provider)
  const openSettings = useSettings(s => s.openSettings)
  const { data: balance } = useProviderBalance(provider)
  const { data: providers } = useQuery({ queryKey: ['providers'], queryFn: providersApi.list, staleTime: 5 * 60_000 })
  const name = providers?.find(p => p.provider === provider)?.display_name ?? provider
  const noCredit = !!provider && !!balance && balance.supported && balance.usable === false
  useEffect(() => {
    if (!noCredit) { resolve('balance'); return }
    raise({
      id: 'balance', tone: 'warn', icon: Wallet, group: 'problem',
      title: `${name} has no usable credit.`,
      text: 'Runs on this provider will fail until credit is added.',
      actions: [{ label: 'Open providers', onClick: () => openSettings('models') }],   // navigation only: the alert clears when credit exists
    })
  }, [noCredit, name, raise, resolve, openSettings])
}
