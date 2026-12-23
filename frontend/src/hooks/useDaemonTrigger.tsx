import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Play } from 'lucide-react'
import { daemonsApi } from '@/api/daemons'
import { rememberQueued } from '@/lib/daemonStarts'
import { Button, Dialog } from '@/ui'

// "Run now" for a daemon, from anywhere that offers it. A daemon runs once at a time: while one run is going the server refuses
// another, and the user is asked whether to queue it. Only one manual run can wait; sending again only replaces its extra context.

export type DaemonTriggerOutcome =
  | { kind: 'started'; executionId: string; contextUsed: boolean }
  /** it waits behind the run that is going; `replaced`: it was already waiting and only got the new context */
  | { kind: 'queued'; executionId: string; contextUsed: boolean; replaced: boolean }
  /** a manual run already waits and there was nothing new to give it */
  | { kind: 'already-waiting' }
  | { kind: 'declined' }

export function triggerSentence(o: DaemonTriggerOutcome): string {
  if (o.kind === 'queued') return o.replaced ? 'The waiting run has your new context.' : 'Queued. It starts when the current run ends.'
  if (o.kind === 'already-waiting') return 'A run of this daemon is already waiting to start.'
  return ''
}

function alreadyRunning(e: unknown): { queued: boolean } | null {
  const err = e as { status?: number; detail?: { code?: string; queued?: boolean } } | undefined
  return err?.status === 409 && err.detail?.code === 'daemon_already_running' ? { queued: !!err.detail.queued } : null
}

interface Question { name: string; replace: boolean; hasContext: boolean }

/** `trigger` starts (or queues) a run; render `dialog` once in the component that calls it. Other failures are thrown. */
export function useDaemonTrigger() {
  const qc = useQueryClient()
  const [question, setQuestion] = useState<Question | null>(null)
  const answer = useRef<((yes: boolean) => void) | null>(null)

  const close = (yes: boolean) => { answer.current?.(yes); answer.current = null; setQuestion(null) }
  const ask = (q: Question) => new Promise<boolean>(resolve => { answer.current = resolve; setQuestion(q) })
  useEffect(() => () => { answer.current?.(false); answer.current = null }, [])     // leaving the screen is a "no"

  const refresh = (name: string) => {
    void qc.invalidateQueries({ queryKey: ['daemons'] })
    void qc.invalidateQueries({ queryKey: ['daemon', name] })
    void qc.invalidateQueries({ queryKey: ['daemon-executions', name] })
  }

  const trigger = async (name: string, context?: string): Promise<DaemonTriggerOutcome> => {
    const send = async (queue: boolean, replaced = false): Promise<DaemonTriggerOutcome> => {
      const r = await daemonsApi.trigger(name, context, queue)
      if (r.queued) rememberQueued(r.execution_id)      // its start is told in the notification list
      refresh(name)
      const base = { executionId: r.execution_id, contextUsed: !!r.context_used }
      return r.queued ? { kind: 'queued', replaced, ...base } : { kind: 'started', ...base }
    }
    try {
      return await send(false)
    } catch (e) {
      const running = alreadyRunning(e)
      if (!running) throw e
      refresh(name)
      // sending again without context would wipe what the waiting run was given, so there is nothing to ask
      if (running.queued && !context) return { kind: 'already-waiting' }
      if (!await ask({ name, replace: running.queued, hasContext: !!context })) return { kind: 'declined' }
      return send(true, running.queued)
    }
  }

  const dialog = question && (
    <Dialog open onOpenChange={o => { if (!o) close(false) }} icon={<Play size={14} />} width={420}
      title={question.replace ? 'A run is already waiting' : 'Queue another run?'}
      description={question.name}
      footer={<>
        <Button onClick={() => close(false)}>Cancel</Button>
        <span className="u-grow" />
        <Button variant="primary" onClick={() => close(true)}>{question.replace ? 'Replace context' : 'Queue run'}</Button>
      </>}>
      <p className="u-lead">
        {question.replace
          ? 'Only one manual run can wait. Replace its extra context with what you just typed?'
          : 'This daemon is already running. Queue another run to start when it finishes?'}
      </p>
      {!question.replace && question.hasContext && <p className="u-help">What you typed goes with the queued run.</p>}
    </Dialog>
  )

  return { trigger, dialog }
}
