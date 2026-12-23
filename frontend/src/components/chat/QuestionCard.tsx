import { useEffect, useState } from 'react'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { executionsApi } from '@/api/executions'
import { extractErrorDetail } from '@/lib/errors'
import { cn } from '@/lib/utils'
import { useChatStore, type QuestionBlock } from '@/store/chatStore'
import type { APIError, AskQuestion, QuestionAnswers } from '@/types/api'
import { Button, Kbd } from '@/ui'

// UX-03: a question the model asked in the middle of a run, in the conversation where the `ask_user` call was. One question at a
// time ("1 of 3", arrows to go back and change an answer before submitting), plain option rows (the first one of a single-choice question chosen
// to start with), an "Other" row, Skip for this question, a small "Skip all" for the set, and Next / Submit (Ctrl+Enter). It stays afterwards as a
// summary of the answers. A question nobody answers is let go by the backend; the run then goes on by itself.

interface Pick { labels: string[]; other: boolean; text: string }

const timeOf = (epochSeconds: number) => new Date(epochSeconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
const shown = (a: string | string[] | undefined): string => (Array.isArray(a) ? a.join(', ') : a ?? '')

/** What a pick says, in the shape the backend wants: a label or the typed words for one choice, a list for several; null = no answer yet. */
function answerOf(q: AskQuestion, p: Pick): string | string[] | null {
  const typed = p.text.trim()
  const parts = [...p.labels, ...(p.other && typed ? [typed] : [])]
  if (parts.length === 0 || (p.other && !typed)) return null
  return q.multi_select ? parts : parts[0]
}
/** A single-choice question starts on its first option; several-choice ones start empty. */
const startPick = (q: AskQuestion): Pick => ({ labels: !q.multi_select && q.options[0] ? [q.options[0].label] : [], other: false, text: '' })

export default function QuestionCard({ block }: { block: QuestionBlock }) {
  if (block.status === 'waiting' && block.token) return <OpenQuestion block={block} />
  return <AnsweredQuestion block={block} />
}

function OpenQuestion({ block }: { block: QuestionBlock }) {
  const qc = useQueryClient()
  const resolveQuestion = useChatStore(s => s.resolveQuestion)
  const qs = block.questions
  const [page, setPage] = useState(0)
  const [picks, setPicks] = useState<Pick[]>(() => qs.map(startPick))
  const [skipped, setSkipped] = useState<Set<number>>(new Set())
  const [busy, setBusy] = useState<'answer' | 'skip' | null>(null)
  const [error, setError] = useState<string | null>(null)

  const q = qs[page]
  const p = picks[page]
  const multi = !!q.multi_select
  const last = page === qs.length - 1
  const answered = (i: number) => answerOf(qs[i], picks[i]) !== null
  const settled = (i: number) => skipped.has(i) || answered(i)
  const canSubmit = qs.every((_, i) => settled(i))

  // choosing something on a page that was skipped takes the skip back
  const set = (f: (p: Pick) => Pick) => {
    setPicks(ps => ps.map((x, j) => (j === page ? f(x) : x)))
    setSkipped(s => { if (!s.has(page)) return s; const n = new Set(s); n.delete(page); return n })
  }
  const pickLabel = (label: string, on: boolean) => set(cur => (multi
    ? { ...cur, labels: on ? [...cur.labels, label] : cur.labels.filter(x => x !== label) }
    : { labels: on ? [label] : [], other: false, text: cur.text }))
  const pickOther = (on: boolean) => set(cur => (multi ? { ...cur, other: on } : { labels: [], other: on, text: cur.text }))

  // `skips` is passed in when a skip is part of the same click (the state update is not in this render yet)
  const send = async (all: 'skip' | 'answer', skips: Set<number> = skipped) => {
    if (!block.executionId || !block.token) return
    const answers: QuestionAnswers = {}
    const skippedTexts: string[] = []
    qs.forEach((x, i) => { const a = answerOf(x, picks[i]); if (a !== null && !skips.has(i)) answers[x.question] = a; else skippedTexts.push(x.question) })
    // every question skipped is the whole set skipped
    const dismiss = all === 'skip' || Object.keys(answers).length === 0
    setBusy(dismiss ? 'skip' : 'answer'); setError(null)
    try {
      const r = await executionsApi.answer(block.executionId, { question_token: block.token, ...(dismiss ? { dismiss: true } : { answers, ...(skippedTexts.length ? { skipped: skippedTexts } : {}) }) })
      resolveQuestion(block.token, r.status, dismiss ? null : answers, dismiss ? null : skippedTexts)
      void qc.invalidateQueries({ queryKey: ['executions-running'] })
    } catch (e) {
      if ((e as APIError | undefined)?.status === 404) {
        resolveQuestion(block.token, 'timed_out')     // answered somewhere else, timed out, or the run was stopped
        void qc.invalidateQueries({ queryKey: ['executions-running'] })
      } else setError(extractErrorDetail(e, 'Could not send your answer. Check the connection and try again.'))
    } finally { setBusy(null) }
  }

  const go = (to: number) => { setError(null); setPage(Math.max(0, Math.min(qs.length - 1, to))) }
  const next = () => { if (last) { if (canSubmit) void send('answer') } else if (answered(page)) go(page + 1) }
  const skipThis = () => {
    const skips = new Set(skipped).add(page)
    setSkipped(skips)
    if (!last) go(page + 1)
    else if (qs.every((_, i) => i === page || settled(i))) void send('answer', skips)     // the last one: what was answered goes, the rest skipped
  }
  const primaryOn = last ? canSubmit : answered(page)

  // Ctrl+Enter (or Cmd+Enter) is Next / Submit
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && busy === null && primaryOn) { e.preventDefault(); next() } }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  const name = `q-${block.token}-${page}`
  return (
    <div className="u-qp-wrap">
      <section className="u-qp" aria-label="EVA asks you a question">
        <div className="u-qp-head">
          <span className="u-qp-q">{q.question}</span>
          {qs.length > 1 && (
            <span className="u-qp-pager">
              <button type="button" aria-label="Previous question" disabled={page === 0 || busy !== null} onClick={() => go(page - 1)}><ChevronLeft size={16} /></button>
              <span aria-live="polite">{page + 1} of {qs.length}</span>
              <button type="button" aria-label="Next question" disabled={last || busy !== null} onClick={() => go(page + 1)}><ChevronRight size={16} /></button>
            </span>
          )}
        </div>

        <fieldset className="u-qp-opts" disabled={busy !== null}>
          <legend className="u-sr">{q.question}{multi ? ' (choose any that apply)' : ''}</legend>
          {q.options.map(o => {
            const on = !skipped.has(page) && p.labels.includes(o.label)
            return (
              <label key={o.label} className={cn('u-qp-opt', on && 'u-on')}>
                <input type={multi ? 'checkbox' : 'radio'} name={name} checked={on} onChange={e => pickLabel(o.label, e.target.checked)} />
                <span className="u-qp-txt"><span className="u-qp-label">{o.label}</span>{o.description ? <span className="u-qp-desc">{o.description}</span> : null}</span>
              </label>
            )
          })}
          <label className={cn('u-qp-opt', p.other && !skipped.has(page) && 'u-on')}>
            <input type={multi ? 'checkbox' : 'radio'} name={name} checked={p.other && !skipped.has(page)} onChange={e => pickOther(e.target.checked)} />
            <span className="u-qp-txt">
              <span className="u-qp-label">Other</span>
              {p.other && !skipped.has(page) && (
                <input type="text" className="u-q-other" aria-label={`Your own answer to: ${q.question}`} maxLength={2000} autoFocus placeholder="Type your answer"
                  value={p.text} onChange={e => set(cur => ({ ...cur, text: e.target.value }))} />
              )}
            </span>
          </label>
        </fieldset>

        {error && <div className="u-inline-note u-bad" role="alert">{error}</div>}
        <div className="u-qp-foot">
          {qs.length > 1 && <button type="button" className="u-sg-link u-qp-skipall" disabled={busy !== null} onClick={() => { void send('skip') }}>Skip all</button>}
          <span className="u-grow" />
          <Button size="sm" loading={busy === 'skip'} disabled={busy !== null} onClick={() => (qs.length === 1 ? void send('skip') : skipThis())}>Skip</Button>
          <Button size="sm" variant="primary" loading={busy === 'answer'} disabled={busy !== null || !primaryOn} onClick={next}>
            {last ? 'Submit' : 'Next'} <Kbd>Ctrl</Kbd><Kbd>↵</Kbd>
          </Button>
        </div>
      </section>
      <div className="u-qp-status">
        <span className="u-qp-pill">Needs your input</span>
        {block.expiresAt ? <span>EVA carries on by itself if nobody answers by {timeOf(block.expiresAt)}.</span> : null}
      </div>
    </div>
  )
}

const OVER: Record<string, string> = {
  dismissed: 'You skipped these questions.',
  timed_out: 'No answer in time. EVA went on by itself.',
  cancelled: 'The run was stopped while this question waited.',
}

function AnsweredQuestion({ block }: { block: QuestionBlock }) {
  // the same card as the open question (480px, centred, header strip, rows), so the question shrinks into its summary in place
  const answered = block.status === 'answered'
  return (
    <div className="u-qp-wrap">
      <section className="u-qp" aria-label="A question EVA asked">
        <div className="u-qp-head">
          <span className="u-qp-q">EVA asked</span>
          {!answered && <span className="u-qa-over">{OVER[block.status] ?? ''}</span>}
        </div>
        {block.questions.map((q, i) => {
          const skipped = block.skipped?.includes(q.question)
          const answer = shown(block.answers?.[q.question]) || (block.response ?? '')
          return (
            <div key={i} className="u-qa-row">
              <span className="u-qp-desc">{q.question}</span>
              {answered && <span className={skipped ? 'u-qp-desc' : 'u-qp-label'}>{skipped ? 'Skipped' : answer}</span>}
            </div>
          )
        })}
        {answered && block.response && !block.answers && <div className="u-qa-row"><span className="u-qp-label">{block.response}</span></div>}
      </section>
    </div>
  )
}
