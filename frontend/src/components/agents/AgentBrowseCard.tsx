import { Bot } from 'lucide-react'

// ── Agent browse idle state ──────────────────────────────────────────────────
export default function AgentBrowseCard() {
  return (
    <div className="flex flex-col items-center justify-center min-h-[60vh] gap-4 px-6 select-none">
      <div
        className="w-16 h-16 rounded-2xl flex items-center justify-center mb-2"
        style={{
          background: 'color-mix(in srgb, var(--neural) 10%, transparent)',
          border: '1px solid color-mix(in srgb, var(--neural) 25%, transparent)',
          boxShadow: 'none',
        }}
      >
        <Bot size={30} style={{ color: 'var(--neural)' }} />
      </div>
      <div className="text-center">
        <p
          className="font-semibold tracking-tight"
          style={{ fontSize: 'var(--fs-display)', color: 'var(--text)', lineHeight: 1.15 }}
        >
          Agent Mode
        </p>
        <p
          className="mt-2"
          style={{ fontSize: 'var(--fs-md)', color: 'var(--text-3)', letterSpacing: '0.01em' }}
        >
          Create or select an agent
        </p>
      </div>
      <p
        className="text-center max-w-xs"
        style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', lineHeight: 1.65, marginTop: '0.5rem' }}
      >
        Agents run autonomously with their own model, system prompt, and tool access.
        Click <strong style={{ color: 'var(--neural)' }}>Monitor</strong> on any agent to view its last execution here.
      </p>
    </div>
  )
}
