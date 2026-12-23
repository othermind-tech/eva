import { useState } from 'react'
import { RotateCcw, Settings, SlidersHorizontal } from 'lucide-react'
import type { AgentMode, ToolApprovalMode, SkillsMode } from '@/types/api'
import { useSettings } from '@/settings/settingsStore'
import { AGENT_MODE_OPTIONS, APPROVAL_OPTIONS, SKILL_MODE_OPTIONS } from '@/lib/modeOptions'
import { Button, Chip, Popover, Segmented } from '@/ui'

// ─── Session patch shape (subset of SessionConfig) ───────────────────────────
export interface ModesPatch {
  agent_mode?: AgentMode
  tool_approval_mode?: ToolApprovalMode
  skills_mode?: SkillsMode
}

export interface ModesButtonProps {
  agentMode: AgentMode
  toolApproval: ToolApprovalMode
  skillMode: SkillsMode
  /** Called with a partial patch, wired to sessionStore.setConfig */
  onChange: (patch: ModesPatch) => void
}

// ─── Option tables ───────────────────────────────────────────────────────────
const AGENT_DESC: Record<AgentMode, string> = {
  auto: 'EVA decides plan vs. chat per turn.',
  chat: 'Just chat — no autonomous plans or multi-step actions.',
  plan_execute: 'Always draft a plan, then execute step-by-step.',
}
const APPROVAL_DESC: Record<ToolApprovalMode, string> = {
  auto: 'Doesn’t ask before ordinary actions. Still asks about risky actions, protected files, changes outside your workspace and project rules.',
  always_ask: 'Asks before every change or destructive action. Read-only tools run silently.',
  per_conversation: 'Asks once per conversation, then approves further actions for up to 7 days. Risky actions, protected files and changes outside your workspace still ask.',
}
const SKILL_DESC: Record<SkillsMode, string> = {
  auto: 'EVA picks a skill if relevant, otherwise none.',
  enabled: 'Always apply the active skill preset.',
  disabled: 'Never use a skill preset — pure model behaviour.',
}
// the names come from lib/modeOptions.ts (shared with Settings); only the help lines are the composer's own
const AGENT_OPTS = AGENT_MODE_OPTIONS.map(o => ({ ...o, desc: AGENT_DESC[o.value] }))
const APPROVAL_OPTS = APPROVAL_OPTIONS.map(o => ({ ...o, desc: APPROVAL_DESC[o.value] }))
const SKILL_OPTS = SKILL_MODE_OPTIONS.map(o => ({ ...o, desc: SKILL_DESC[o.value] }))
const DEFAULTS = { agentMode: 'auto' as AgentMode, toolApproval: 'auto' as ToolApprovalMode, skillMode: 'auto' as SkillsMode }

const descOf = <T extends string>(opts: { value: T; desc: string }[], v: T) => opts.find(o => o.value === v)?.desc

/** The mode chip in the composer: quick switches for this chat's agent mode, tool approval and skill mode. The same settings live in Settings (Behaviour, Permissions). */
export function ModesButton({ agentMode, toolApproval, skillMode, onChange }: ModesButtonProps) {
  const [open, setOpen] = useState(false)
  const openSettings = useSettings(s => s.openSettings)
  const changed = [agentMode !== DEFAULTS.agentMode, toolApproval !== DEFAULTS.toolApproval, skillMode !== DEFAULTS.skillMode].filter(Boolean).length
  const label = AGENT_OPTS.find(o => o.value === agentMode)?.label ?? 'Auto'

  return (
    <Popover open={open} onOpenChange={setOpen} side="top" align="start" width={340}
      trigger={<Chip expanded={open} aria-label="Mode settings" accent={changed > 0}><SlidersHorizontal size={13} aria-hidden /> {label}{changed > 0 && <span className="u-faint"> · {changed} changed</span>}</Chip>}>
      <div className="u-pop-form">
        <div className="u-row u-pop-head"><b className="u-grow">Chat Modes</b>
          <Button size="sm" variant="ghost" disabled={changed === 0} onClick={() => onChange({ agent_mode: DEFAULTS.agentMode, tool_approval_mode: DEFAULTS.toolApproval, skills_mode: DEFAULTS.skillMode })}><RotateCcw size={12} /> Reset</Button>
        </div>
        <div className="u-fg">
          <span className="u-gl">Agent</span>
          <Segmented label="Agent mode" value={agentMode} onChange={v => onChange({ agent_mode: v })} options={AGENT_OPTS.map(o => ({ value: o.value, label: o.label }))} />
          <span className="u-gh">{descOf(AGENT_OPTS, agentMode)}</span>
        </div>
        <div className="u-fg">
          <span className="u-gl">Approval</span>
          <Segmented label="Tool approval" value={toolApproval} onChange={v => onChange({ tool_approval_mode: v })} options={APPROVAL_OPTS.map(o => ({ value: o.value, label: o.label }))} />
          <span className="u-gh">{descOf(APPROVAL_OPTS, toolApproval)}</span>
        </div>
        <div className="u-fg">
          <span className="u-gl">Skills</span>
          <Segmented label="Skill mode" value={skillMode} onChange={v => onChange({ skills_mode: v })} options={SKILL_OPTS.map(o => ({ value: o.value, label: o.label }))} />
          <span className="u-gh">{descOf(SKILL_OPTS, skillMode)}</span>
        </div>
        <button type="button" className="u-link u-row" style={{ textDecoration: 'none' }} onClick={() => { setOpen(false); openSettings('behaviour') }}><Settings size={13} /> Change Settings</button>
      </div>
    </Popover>
  )
}
