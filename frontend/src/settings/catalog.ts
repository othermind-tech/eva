import { BarChart2, Brain, Info, KeyRound, Palette, ShieldCheck, SlidersHorizontal, User, Cpu, type LucideIcon } from 'lucide-react'
import type { SettingsCategory } from './settingsStore'
import { SUPPORT_EMAIL } from '@/lib/edition'

/** The Settings categories, in nav order. `group` draws a divider between groups. */
export const CATEGORIES: { id: SettingsCategory; label: string; icon: LucideIcon; group: number }[] = [
  { id: 'account', label: 'Account', icon: User, group: 0 },
  { id: 'usage', label: 'Usage and cost', icon: BarChart2, group: 0 },
  { id: 'appearance', label: 'Appearance', icon: Palette, group: 1 },
  { id: 'models', label: 'Models and providers', icon: Cpu, group: 1 },
  { id: 'keys', label: 'API keys', icon: KeyRound, group: 1 },
  { id: 'behaviour', label: 'Behaviour', icon: SlidersHorizontal, group: 1 },
  { id: 'permissions', label: 'Permissions and safety', icon: ShieldCheck, group: 1 },
  { id: 'memory', label: 'Memory', icon: Brain, group: 1 },
  { id: 'about', label: 'About', icon: Info, group: 2 },
]

/**
 * Search index: one entry per setting row (`desktopOnly`: the row exists only in the Windows desktop app, so search leaves it out elsewhere) (the `rowId` is the `data-row` on the row, so a result can scroll to it and flash it).
 * Keep in step with the pages; `words` are extra search terms people might type.
 */
export const INDEX: { category: SettingsCategory; rowId: string; title: string; words?: string; desktopOnly?: boolean }[] = [
  { category: 'account', rowId: 'full-name', title: 'Full name', words: 'profile identity' },
  { category: 'account', rowId: 'preferred-name', title: 'Preferred name', words: 'nickname' },
  { category: 'account', rowId: 'password', title: 'Password', words: 'change sign in security' },
  { category: 'account', rowId: 'about-you', title: 'About you', words: 'description bio role' },
  { category: 'account', rowId: 'language', title: 'Language', words: 'reply locale translation' },
  { category: 'account', rowId: 'location', title: 'Location', words: 'city country weather' },
  { category: 'account', rowId: 'timezone', title: 'Time zone', words: 'timezone schedule clock' },
  { category: 'usage', rowId: '', title: 'Usage and cost', words: 'tokens spend billing analytics executions' },
  { category: 'appearance', rowId: 'theme', title: 'Theme', words: 'dark light system mode' },
  { category: 'appearance', rowId: 'accent', title: 'Accent colour', words: 'color highlight' },
  { category: 'appearance', rowId: 'density', title: 'Density', words: 'compact comfortable spacing' },
  { category: 'appearance', rowId: 'text-size', title: 'Text size', words: 'font large' },
  { category: 'models', rowId: 'providers', title: 'Configured providers', words: 'balance credit ready' },
  { category: 'models', rowId: 'default-provider', title: 'Default provider', words: 'primary' },
  { category: 'models', rowId: 'default-model', title: 'Default model', words: 'capabilities vision tools context' },
  { category: 'models', rowId: 'default-reasoning', title: 'Reasoning level (model)', words: 'thinking effort' },
  { category: 'models', rowId: 'fallback-chain', title: 'Fallback chain', words: 'backup failover' },
  { category: 'keys', rowId: 'key-provider', title: 'Provider keys', words: 'api key add save remove' },
  { category: 'keys', rowId: 'ollama-url', title: 'Ollama base URL', words: 'local models host' },
  { category: 'behaviour', rowId: 'agent-mode', title: 'Agent mode', words: 'plan chat auto' },
  { category: 'behaviour', rowId: 'skill-mode', title: 'Skill mode', words: 'presets' },
  { category: 'behaviour', rowId: 'reasoning', title: 'Reasoning level', words: 'thinking effort' },
  { category: 'behaviour', rowId: 'plan-approval', title: 'Plan approval', words: 'review multi-step' },
  { category: 'behaviour', rowId: 'skip-steps', title: 'Skip completed steps', words: 'lookahead' },
  { category: 'behaviour', rowId: 'step-limit', title: 'When a task reaches its step limit', words: 'step limit keep going ask continue ceiling' },
  { category: 'behaviour', rowId: 'step-extensions', title: 'Step extensions', words: 'step limit' },
  { category: 'permissions', rowId: 'tool-approval', title: 'Tool approval', words: 'ask trust confirm' },
  { category: 'permissions', rowId: 'allowed-authority', title: 'Allowed authority', words: 'read mutating destructive risk' },
  { category: 'permissions', rowId: 'project-rules', title: 'Changes to project rules', words: 'policies policy' },
  { category: 'permissions', rowId: 'shell-safety', title: 'Shell safety', words: 'readonly commands' },
  { category: 'permissions', rowId: 'pii-redaction', title: 'PII redaction', words: 'privacy emails phone' },
  { category: 'permissions', rowId: 'risk-guard', title: 'Ask before risky actions', words: 'risk guard high medium never safety rating ask first daemon refuse' },
  { category: 'permissions', rowId: 'attachment-delete-choice', title: 'When I delete a conversation', words: 'files library uploads attachments delete keep ask' },
  { category: 'permissions', rowId: 'protected-files', title: 'Protected files', words: 'patterns paths never edit' },
  { category: 'permissions', rowId: 'decision-analyzer', title: 'Second opinion on risk', words: 'decision analyzer model endpoint service token judge advanced' },
  { category: 'memory', rowId: 'chat-memory', title: 'Chat memory', words: 'remember facts' },
  { category: 'memory', rowId: 'agent-memory', title: 'Agent memory', words: 'scope learn' },
  { category: 'memory', rowId: 'rewind-memory', title: 'Rewind and what EVA learned', words: 'undo delete keep facts' },
  { category: 'about', rowId: 'version', title: 'Version', words: 'update build' },
  { category: 'about', rowId: 'start-at-sign-in', title: 'Start EVA when I sign in', words: 'startup login windows tray launch boot daemons schedule', desktopOnly: true },
  { category: 'about', rowId: 'whats-new', title: 'What’s new', words: 'changelog release notes' },
  { category: 'about', rowId: 'docs', title: 'Documentation', words: 'help guide' },
  { category: 'about', rowId: 'privacy', title: 'Privacy policy', words: 'data privacy policy terms store github address url' },
  // the row exists only while the edition has a support address (lib/brand.ts)
  ...(SUPPORT_EMAIL ? [{ category: 'about' as const, rowId: 'support', title: 'Support', words: 'help contact email problem report' }] : []),
]
