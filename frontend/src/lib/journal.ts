// The project journal (`journal.eva`) as entries, for the project's Journal tab (S-17).
//
// After every run in a project the backend's artifact updater appends one line (core/project/artifact_updater.py):
//
//   [2026-11-17T10:00:00Z agent=eva turn=3] Execution <id> completed. Artifact updates applied: 2.
//     Changes: tasks.eva (+1/-1): +"added line" -"removed line" | errors.eva (+1/-0): +"..." (+3 more)
//     Policy change(s) waiting for your approval: 1.
//
// (all on one line). `Changes:` is there only when the run changed something: per file `(+added/-removed)`, then at
// most 6 added (`+"..."`) and 6 removed (`-"..."`) lines, each cut at 140 characters, `(+N more)` for the ones left
// out, and the whole part cut at 1200 characters. Other journal lines (a decision on a policy proposal, an expiry) are
// plain readable sentences. Anything this does not recognise is kept as a plain line, never dropped.

export interface JournalChangeLine { sign: '+' | '-'; text: string; cut: boolean }

export interface JournalFileChange {
  file:    string
  added:   number
  removed: number
  lines:   JournalChangeLine[]
  more:    number            // lines left out of `lines` by the backend ("(+N more)")
}

export interface JournalEntry {
  id:        number          // position in the file, oldest = 0
  stamp:     string | null   // ISO time from the bracket, when there is one
  agent:     string | null
  turn:      number | null
  text:      string          // the sentence part, without the Changes / policy parts
  changes:   JournalFileChange[]
  truncated: boolean         // the changes part was cut at the backend's character limit
  proposed:  number          // "Policy change(s) waiting for your approval: N."
}

const HEAD_RE    = /^\[(\S+)\s+agent=(\S+?)(?:\s+turn=(\d+))?\]\s*(.*)$/
const POLICY_RE  = /\s*Policy change\(s\) waiting for your approval:\s*(\d+)\.\s*$/
const FILE_SPLIT = /\s\|\s(?=[^\s|]+\.eva \(\+\d+\/-\d+\):)/
const FILE_RE    = /^([^\s|]+\.eva) \(\+(\d+)\/-(\d+)\):\s*(.*)$/s
const MORE_RE    = /\s*\(\+(\d+) more\)\s*$/
const ITEM_SPLIT = /(?<=")\s+(?=[+-]")/   // between items; each item keeps its closing quote

// `+"a" -"b"` -> lines. An item ends with its closing quote; the last one may have lost it to the character limit.
function parseItems(body: string): { lines: JournalChangeLine[]; cut: boolean } {
  const lines: JournalChangeLine[] = []
  let cut = false
  for (const raw of body.trim().split(ITEM_SPLIT)) {
    const m = raw.match(/^([+-])"(.*)$/s)
    if (!m) continue
    let text = m[2]
    if (text.endsWith('"')) text = text.slice(0, -1)
    else cut = true
    lines.push({ sign: m[1] as '+' | '-', text, cut: text.endsWith('…') })
  }
  return { lines, cut }
}

export function parseChanges(part: string): { changes: JournalFileChange[]; truncated: boolean } {
  const changes: JournalFileChange[] = []
  let truncated = part.endsWith('…') && !/"\s*$/.test(part)
  for (const seg of part.split(FILE_SPLIT)) {
    const f = seg.trim().match(FILE_RE)
    if (!f) continue
    let body = f[4]
    let more = 0
    const mm = body.match(MORE_RE)
    if (mm) { more = Number(mm[1]); body = body.slice(0, mm.index) }
    const { lines, cut } = parseItems(body)
    if (cut) truncated = true
    changes.push({ file: f[1], added: Number(f[2]), removed: Number(f[3]), lines, more })
  }
  return { changes, truncated }
}

export function parseJournalLine(line: string, id: number): JournalEntry | null {
  const trimmed = line.trim()
  if (!trimmed || trimmed.startsWith('#')) return null          // the file's own header comments
  const head = trimmed.match(HEAD_RE)
  let body = head ? head[4] : trimmed

  let proposed = 0
  const pm = body.match(POLICY_RE)
  if (pm) { proposed = Number(pm[1]); body = body.slice(0, pm.index) }

  let changes: JournalFileChange[] = []
  let truncated = false
  const at = body.indexOf(' Changes: ')
  if (at >= 0) {
    ({ changes, truncated } = parseChanges(body.slice(at + ' Changes: '.length)))
    body = body.slice(0, at)
  }
  return {
    id, stamp: head ? head[1] : null, agent: head ? head[2] : null, turn: head?.[3] ? Number(head[3]) : null,
    text: body.trim(), changes, truncated, proposed,
  }
}

// Every entry of the file, oldest first.
export function parseJournal(text: string): JournalEntry[] {
  const out: JournalEntry[] = []
  text.split(/\r?\n/).forEach(line => {
    const e = parseJournalLine(line, out.length)
    if (e) out.push(e)
  })
  return out
}
