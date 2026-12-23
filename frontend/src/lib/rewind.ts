// Rewind, undo, fork and Summarize from here (backend TR-08 / TR-09): the wording and the small rules the dialog,
// the message menu and the hook share. The mode names and their descriptions are the same text
// as in the documentation, so the screen and the docs match.

import type { APIError, RewindMode, RewindPreview, RewindResult, ForkResult } from '@/types/api'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'

export const MODE_INFO: Record<RewindMode, { name: string; description: string }> = {
  conversation_and_changes: {
    name: 'Restore conversation and changes',
    description: 'Goes back to this point. Later messages are removed, and the files and other changes EVA made after it are put back as they were.',
  },
  conversation_only: {
    name: 'Restore conversation only',
    description: 'Later messages are removed; files and other changes stay as they are now. EVA is told which changes are still in place.',
  },
  changes_only: {
    name: 'Restore changes only',
    description: 'Files and other changes EVA made after this point are put back; the conversation stays as it is. EVA is told the changes were undone.',
  },
}

// The backend's error codes live in `detail.code` (`{detail: {code, message}}`); a plain 409 for a conversation from
// before the record has only a string.
export function errorCode(e: unknown): string | undefined {
  const d = (e as APIError | undefined)?.detail as { code?: unknown } | undefined
  return d && typeof d === 'object' && typeof d.code === 'string' ? d.code : undefined
}

const OFFLINE = "Couldn't reach the server. Check your connection and try again."

// Our own words for the codes the user can act on; anything else shows the server's message as it came.
const TEXTS: Record<string, string> = {
  message_not_found:    "That message is no longer in the conversation. Reload the conversation and try again.",
  confirmation_required: 'Confirm the rewind first.',
  busy:                 'EVA is still answering and did not stop in time. Wait a moment and try again.',
  nothing_to_undo:      'There is nothing to undo.',
  too_late:             'This rewind can no longer be undone: a message was sent after it.',
  empty_fork:           'There is nothing to copy from that point. Choose a later message.',
  no_model:             'Choose a provider and a model first (Settings), then summarize.',
  already_summarised:   'This part is already summarized. Choose a later message.',
  nothing_to_summarise: 'There is nothing to summarize before this message.',
  empty_summary:        'EVA could not write a summary. Try again.',
  summary_failed:       'EVA could not write the summary. Try again in a moment.',
}

export function rewindErrorText(e: unknown, fallback: string): string {
  if (isUnreachableError(e)) return OFFLINE
  const code = errorCode(e)
  if (code && TEXTS[code]) return TEXTS[code]
  return extractErrorDetail(e, fallback)
}

// "Rewound: 6 messages removed, 3 files restored."
const plural = (n: number, one: string, many = one + 's') => `${n} ${n === 1 ? one : many}`

// `yourMessages`: how many of the user's messages the screen showed from the rewind point on. The backend's own
// `messages_removed` counts every record (tool calls and results too), which is far more than the user sees.
export function rewindResultLine(r: RewindResult, yourMessages?: number): string {
  const parts: string[] = []
  if (r.mode !== 'changes_only') {
    parts.push(yourMessages !== undefined
      ? (yourMessages === 1 ? "your message and EVA's answer removed" : `${yourMessages} of your messages and EVA's answers removed`)
      : `${plural(r.messages_removed, 'message')} removed`)
  }
  const back = r.files.filter(f => f.status === 'restored' || f.status === 'deleted').length
  if (r.mode !== 'conversation_only') parts.push(`${plural(back, 'file')} put back`)
  const undone = r.entities.filter(x => x.status === 'undone').length
  if (undone > 0) parts.push(`${plural(undone, 'other change')} undone`)
  // The same file is listed under `files` (status skipped) and `conflicts_skipped`: count it once
  const skipped = new Set([...r.files.filter(f => f.status === 'skipped').map(f => f.path), ...r.conflicts_skipped]).size
  if (skipped > 0) parts.push(`${plural(skipped, 'file')} left as it is`)
  return `Rewound: ${parts.join(', ')}.`
}

// Things that went wrong inside an otherwise successful rewind (a file that could not be put back, a change that
// could not be undone). Shown so a "successful" rewind never hides a failure.
export function rewindProblems(r: { files: RewindResult['files']; entities: RewindResult['entities'] }): string[] {
  const out: string[] = []
  for (const f of r.files) if (f.status === 'failed') out.push(`${f.path}: ${f.reason ?? 'could not be put back'}`)
  for (const x of r.entities) {
    if (x.status === 'failed') out.push(`${x.line}: ${x.detail ?? 'could not be undone'}`)
    else if (x.status === 'unsupported') out.push(`${x.line}: cannot be undone`)
  }
  return out
}

// A path as the file name plus the folder it is in, so a long absolute path stays readable
export function splitPath(path: string): { name: string; dir: string } {
  const i = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'))
  return i < 0 ? { name: path, dir: '' } : { name: path.slice(i + 1) || path, dir: path.slice(0, i) }
}

// The default choice in the dialog: both, unless the preview says there is nothing to put back.
export function defaultMode(p: RewindPreview): RewindMode {
  return p.has_changes ? 'conversation_and_changes' : 'conversation_only'
}

// Modes the dialog offers. The two that touch changes only appear when the preview says there are some; otherwise
// the dialog is the plain conversation rewind (no choice at all).
export function offeredModes(p: RewindPreview): RewindMode[] {
  return p.has_changes ? ['conversation_and_changes', 'conversation_only', 'changes_only'] : ['conversation_only']
}

// Fork: shown only when the backend copied the scratch folder of a conversation with no project, and something
// did not come along.
export function forkNotes(f: ForkResult): string[] {
  const out: string[] = []
  const files = f.files ?? {}
  if (files.skipped_protected?.length) out.push(`${plural(files.skipped_protected.length, 'protected file')} left out: ${files.skipped_protected.join(', ')}`)
  if (files.may_differ?.length) out.push(`May differ from the original: ${files.may_differ.join(', ')}`)
  if (files.error) out.push(files.error)
  return out
}
