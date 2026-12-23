import type { AgentMode, ToolApprovalMode, SkillsMode } from '@/types/api'

// One set of names for the three chat modes, used by the composer's mode panel and by Settings, so the same option is never called two things.
// (The backend stores the values: `chat`, `plan_execute`, `auto`, `always_ask`, `per_conversation`, `enabled`, `disabled`.)

export const AGENT_MODE_OPTIONS: { value: AgentMode; label: string }[] = [
  { value: 'auto', label: 'Auto' }, { value: 'chat', label: 'Chat' }, { value: 'plan_execute', label: 'Plan' },
]

export const APPROVAL_OPTIONS: { value: ToolApprovalMode; label: string }[] = [
  { value: 'auto', label: 'Auto' }, { value: 'always_ask', label: 'Ask' }, { value: 'per_conversation', label: 'Trust' },
]

export const SKILL_MODE_OPTIONS: { value: SkillsMode; label: string }[] = [
  { value: 'auto', label: 'Auto' }, { value: 'enabled', label: 'On' }, { value: 'disabled', label: 'Off' },
]
