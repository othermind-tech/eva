import { Zap, Brain, Code2, FileSearch, Wrench, Lightbulb, BookOpen, Rocket } from 'lucide-react'
import { useAuthStore } from '@/store/authStore'
import { useSessionStore } from '@/store/sessionStore'
import { useSettings } from '@/settings/settingsStore'
import { Chip, logoFor, useResolvedTheme } from '@/ui'

interface Props {
  onSelect: (text: string) => void
}

const SUGGESTIONS = [
  { icon: Brain, label: 'Think through a problem', sub: 'Step-by-step reasoning & analysis', prompt: 'Help me think through this step by step: ' },
  { icon: Code2, label: 'Write or review code', sub: 'Debug, refactor, explain code', prompt: 'Review this code and suggest improvements:\n\n```\n\n```' },
  { icon: FileSearch, label: 'Search knowledge base', sub: 'Find answers from your documents', prompt: 'Search my knowledge base and summarize what you find about: ' },
  { icon: Wrench, label: 'Use tools to get things done', sub: 'Web search, file ops, and more', prompt: 'Use your available tools to help me: ' },
  { icon: Rocket, label: 'Execute a multi-step plan', sub: 'Break down & complete complex tasks', prompt: 'Create and execute a step-by-step plan to: ' },
  { icon: Lightbulb, label: 'Brainstorm ideas', sub: 'Creative exploration & suggestions', prompt: 'Brainstorm creative ideas for: ' },
  { icon: BookOpen, label: 'Explain a concept', sub: 'Clear, detailed explanations', prompt: 'Explain this concept in depth, with examples: ' },
  { icon: Zap, label: 'Quick answer', sub: 'Fast, direct response', prompt: '' },
]

/** The new-chat screen: a greeting, the model in use, and a few starting points (a click fills the message box). */
export default function EmptyState({ onSelect }: Props) {
  const username = useAuthStore(s => s.username)
  const config = useSessionStore(s => s.config)
  const openSettings = useSettings(s => s.openSettings)
  const theme = useResolvedTheme()
  const greeting = username ? getGreeting(username) : 'What can I help with?'

  return (
    <div className="u-empty">
      <img src={logoFor(theme)} alt="EVA" width={56} height={56} style={{ margin: '0 auto 14px', display: 'block' }} />
      <h1>{greeting}</h1>
      <p className="u-muted" style={{ margin: 0 }}>
        {config.model
          ? <>Running on <span className="u-mono" style={{ color: 'var(--accent)' }}>{config.model}</span></>
          : <>No model chosen yet. <button type="button" className="u-link" onClick={() => openSettings('models')}>Choose a model to get started</button></>}
      </p>
      <div className="u-sugg">
        {SUGGESTIONS.map(({ icon: Icon, label, sub, prompt }) => (
          <Chip key={label} title={sub} onClick={() => onSelect(prompt)}><Icon size={14} aria-hidden /> {label}</Chip>
        ))}
      </div>
      <p className="u-faint" style={{ fontSize: 'var(--fs-xs)', marginTop: 18 }}>Click a suggestion to get started, or type your own message below</p>
    </div>
  )
}

function getGreeting(username: string): string {
  const hour = new Date().getHours()
  const name = username.charAt(0).toUpperCase() + username.slice(1)
  if (hour < 12) return `Good morning, ${name}`
  if (hour < 17) return `Good afternoon, ${name}`
  return `Good evening, ${name}`
}
