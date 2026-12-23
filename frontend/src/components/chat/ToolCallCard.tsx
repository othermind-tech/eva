import { useEffect, useState } from 'react'
import { Loader2 } from 'lucide-react'
import InlineDisclosure from './InlineDisclosure'
import { callFailed } from '@/lib/activity'
import { useChatStore } from '@/store/chatStore'
import type { ToolCallBlock } from '@/store/chatStore'

interface Props {
  block: ToolCallBlock
}

// Tool results arrive wrapped as {ok, result: {...actual payload...}, metadata}
// (core/tools/dispatcher.py's ToolExecutionResult shape) — describe_tool's own
// "tool" field (the tool being inspected) lives at result.result.tool, not
// result.tool directly. Falls back to a flattened top-level "tool" in case
// that wrapper is ever absent.
function describeToolTargetName(result: unknown): string {
  if (result !== null && typeof result === 'object') {
    const r = result as Record<string, unknown>
    const inner = r.result
    if (inner !== null && typeof inner === 'object' && typeof (inner as Record<string, unknown>).tool === 'string') {
      return (inner as Record<string, unknown>).tool as string
    }
    if (typeof r.tool === 'string') return r.tool
  }
  return ''
}

// The preview pane's screenshot tool (browser_take_screenshot, wire name
// playwright__browser_take_screenshot per Section 88's MCP name-prefixing)
// writes its file under _browser_output/ per playwright.yaml's --output-dir
// and returns an absolute path in the result (--file-paths absolute) rather
// than inlining the image (--image-responses omit). The exact result field
// name isn't pinned down from static inspection of the bundled/minified
// @playwright/mcp package, so this scans shallowly for any string value
// that looks like an absolute image path instead of hardcoding one field —
// safe if the guess is wrong (falls through to the generic renderer below),
// easy to tighten once confirmed against a real screenshot call.
const IMAGE_PATH_RE = /\.(png|jpe?g|webp)$/i
function findScreenshotPath(result: unknown, depth = 0): string | null {
  if (depth > 2 || result === null || typeof result !== 'object') return null
  for (const v of Object.values(result as Record<string, unknown>)) {
    if (typeof v === 'string' && IMAGE_PATH_RE.test(v) && (v.startsWith('/') || /^[A-Za-z]:[\\/]/.test(v))) {
      return v
    }
    if (typeof v === 'object') {
      const found = findScreenshotPath(v, depth + 1)
      if (found) return found
    }
  }
  return null
}

function ScreenshotThumbnail({ path }: { path: string }) {
  const [dataUrl, setDataUrl] = useState<string | null>(null)
  const [failed,  setFailed]  = useState(false)
  const setPreviewOpen = useChatStore(s => s.setPreviewOpen)

  useEffect(() => {
    let cancelled = false
    window.electronAPI?.readImageFile(path)
      .then(url => { if (!cancelled) setDataUrl(url) })
      .catch(() => { if (!cancelled) setFailed(true) })
    return () => { cancelled = true }
  }, [path])

  if (failed) {
    return <span style={{ fontSize: 'var(--fs-xs)', fontFamily: 'var(--font-mono)', color: 'var(--text-3)' }}>{path}</span>
  }
  if (!dataUrl) {
    return <Loader2 size={14} className="u-spin" style={{ color: 'var(--text-3)' }} />
  }
  return (
    <img
      src={dataUrl}
      alt="Screenshot"
      onClick={() => setPreviewOpen(true)}
      title="Open the preview pane"
      style={{
        maxWidth: 260, maxHeight: 160, borderRadius: 'var(--r-ctl)', display: 'block',
        border: '1px solid var(--border)', cursor: 'pointer',
      }}
    />
  )
}

// What the call was about, in a few words, for the closed card: the path / command / query it was given.
// Only a string argument is shown, on one line; a call with none shows just its name.
const HINT_KEYS = ['path', 'file_path', 'filepath', 'command', 'query', 'url', 'pattern', 'name', 'title']
function argumentHint(input: Record<string, unknown> | undefined): string {
  if (!input) return ''
  const strings = Object.entries(input).filter((e): e is [string, string] => typeof e[1] === 'string' && e[1].trim() !== '')
  const pick = HINT_KEYS.map(k => strings.find(([key]) => key === k)).find(Boolean) ?? strings[0]
  if (!pick) return ''
  const line = pick[1].replace(/\s+/g, ' ').trim()
  return line.length > 70 ? `${line.slice(0, 69)}…` : line
}

// S-13 — search_files / find_files leave protected files out and say how many in `skipped_protected` (the tool's own
// result may sit under `result`, as the dispatcher wraps it).
function skippedProtected(result: unknown): number {
  if (result === null || typeof result !== 'object') return 0
  const r = result as Record<string, unknown>
  const inner = r.result !== null && typeof r.result === 'object' ? (r.result as Record<string, unknown>) : null
  const n = inner?.skipped_protected ?? r.skipped_protected
  return typeof n === 'number' && n > 0 ? n : 0
}

// P-30: a message to the parent chat or a child reads as a sentence ("Sent a message to Research"); the call itself is inside.
function messageLine(toolName: string, result: unknown, isError: boolean | undefined, done: boolean): string | null {
  if (toolName !== 'message_parent' && toolName !== 'message_child') return null
  const r = result !== null && typeof result === 'object' ? (result as Record<string, unknown>) : null
  const inner = r?.result !== null && typeof r?.result === 'object' ? (r.result as Record<string, unknown>) : r
  const to = typeof inner?.to === 'string' && inner.to ? `“${inner.to}”` : toolName === 'message_parent' ? 'the parent chat' : 'a child'
  if (!done) return `Sending a message to ${toolName === 'message_parent' ? 'the parent chat' : 'a child'}`
  if (isError || inner?.error || inner?.sent !== true) return `Message to ${toolName === 'message_parent' ? 'the parent chat' : 'a child'} not sent`
  return `Sent a message to ${to}`
}

export default function ToolCallCard({ block }: Props) {
  const { tool_name, tool_input, result } = block
  const is_error = callFailed(block)     // also a call whose result carries an error (most tools answer ok with one inside)
  const isDone    = result !== undefined
  const isRunning = !isDone

  // A call whose run ended before it got a result (stopped, cancelled, a rejected approval) is closed with a
  // null result. It never ran, so it must not read "done".
  const notRun = result === null
  const statusText = isRunning ? 'running…' : notRun ? 'not run' : is_error ? 'failed' : 'done'
  const sentLine = messageLine(tool_name, result, is_error, isDone)
  const hint = sentLine ? '' : argumentHint(tool_input)
  const hasInput = !!tool_input && Object.keys(tool_input).length > 0

  const summary = (
    <span className="flex items-center gap-1.5" style={{ minWidth: 0 }}>
      {isRunning && <Loader2 size={10} className="u-spin" style={{ color: 'var(--text-3)', flexShrink: 0 }} />}
      {/* the line reads as text (the normal font); monospace stays for the arguments and results inside */}
      <span style={{ color: 'var(--text-2)', flexShrink: 0 }}>{sentLine ?? (tool_name || 'tool')}</span>
      {hint && (
        <span style={{ color: 'var(--text-3)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{hint}</span>
      )}
      <span style={{ color: is_error ? 'var(--bad)' : 'var(--text-3)', flexShrink: 0 }}>· {statusText}</span>
    </span>
  )

  return (
    <InlineDisclosure summary={summary} disabled={!isDone} tone={is_error ? 'danger' : 'default'}>
      {(hasInput || result != null) ? (<>
      {hasInput && (
        <pre style={{
          margin: '0 0 6px', fontSize: 'var(--fs-xs)', color: 'var(--text-3)', fontFamily: 'var(--font-mono)',
          whiteSpace: 'pre-wrap', wordBreak: 'break-word', lineHeight: 1.5, maxHeight: 120, overflow: 'auto',
        }}>
          {JSON.stringify(tool_input, null, 2)}
        </pre>
      )}
      {skippedProtected(result) > 0 && (
        <p style={{ margin: '0 0 6px', fontSize: 'var(--fs-xs)', color: 'var(--warn)', lineHeight: 1.5 }}>
          {skippedProtected(result)} protected file{skippedProtected(result) === 1 ? ' was' : 's were'} left out of this result.
        </p>
      )}
      {typeof result === 'string' ? (
        <pre style={{
          margin: 0,
          fontSize: 'var(--fs-xs)',
          color: is_error ? 'var(--bad)' : 'var(--text-2)',
          fontFamily: 'var(--font-mono)',
          whiteSpace: 'pre-wrap',
          wordBreak: 'break-word',
          lineHeight: 1.6,
          maxHeight: 200,
          overflow: 'auto',
        }}>
          {result}
        </pre>
      ) : result != null && tool_name === 'describe_tool' ? (
        // describe_tool's result carries the target tool's full internal
        // description + JSON parameter schema (core/tools/dispatcher.py's
        // progressive-disclosure mechanism) — that's implementation detail
        // for the model, not something a user should see verbatim. Only
        // the tool name being inspected is meaningful in this UI.
        <div className="flex gap-2 text-xs" style={{ padding: '2px 0' }}>
          <span style={{ color: 'var(--text-3)', fontFamily: 'var(--font-mono)', flexShrink: 0 }}>tool</span>
          <span style={{ color: 'var(--text-2)' }}>{describeToolTargetName(result)}</span>
        </div>
      ) : result != null && findScreenshotPath(result) ? (
        <ScreenshotThumbnail path={findScreenshotPath(result)!} />
      ) : result != null ? (
        Object.entries(result as Record<string, unknown>).map(([k, v]) => (
          <div key={k} className="flex gap-2 text-xs" style={{ padding: '2px 0' }}>
            <span style={{ color: 'var(--text-3)', fontFamily: 'var(--font-mono)', flexShrink: 0 }}>{k}</span>
            {v !== null && typeof v === 'object' ? (
              <pre style={{
                margin: 0, color: 'var(--text-2)', fontFamily: 'var(--font-mono)',
                fontSize: 'var(--fs-xs)', whiteSpace: 'pre-wrap', wordBreak: 'break-word',
              }}>
                {JSON.stringify(v, null, 2)}
              </pre>
            ) : (
              <span style={{ color: 'var(--text-2)' }}>{String(v)}</span>
            )}
          </div>
        ))
      ) : null}
      </>) : null}
    </InlineDisclosure>
  )
}
