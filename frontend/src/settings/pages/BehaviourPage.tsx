import { useQuery } from '@tanstack/react-query'
import { providersApi } from '@/api/tools'
import { useSessionStore } from '@/store/sessionStore'
import type { AgentMode, SkillsMode, StepLimitMode } from '@/types/api'
import { Input, ReasoningPicker, Segmented, SettingRow, Switch } from '@/ui'
import { Page } from '../Page'
import { AGENT_MODE_OPTIONS, SKILL_MODE_OPTIONS } from '@/lib/modeOptions'

/** Settings > Behaviour: how EVA plans, uses skills and reasons. Same session fields as before, saved by the session autosave hook. */
export default function BehaviourPage() {
  const config = useSessionStore(s => s.config)
  const setConfig = useSessionStore(s => s.setConfig)
  const { data: modelCaps } = useQuery({
    queryKey: ['capabilities', config.provider, config.model],
    queryFn: () => providersApi.getCapabilities(config.provider!, config.model!),
    enabled: !!(config.provider && config.model),
    staleTime: 5 * 60_000,
  })

  const agent = config.agent_mode ?? 'auto'
  const skills = config.skills_mode ?? 'auto'
  const stepLimit = config.step_limit_mode ?? 'ask'

  return (
    <Page title="Behaviour" lead="How EVA plans, uses tools, and reasons. These are the defaults for new conversations." session>
      <SettingRow rowId="agent-mode" title="Agent mode" scope="New chats"
        help={agent === 'chat' ? 'No planning. Only chat mode.' : agent === 'plan_execute' ? 'EVA always uses a plan-execute loop.' : 'EVA automatically plans when needed.'}
        control={<Segmented label="Agent mode" value={agent} onChange={v => setConfig({ agent_mode: v as AgentMode })}
          options={AGENT_MODE_OPTIONS} />} />

      <SettingRow rowId="skill-mode" title="Skill mode" scope="New chats"
        help={skills === 'enabled' ? 'Skill presets are always applied.' : skills === 'disabled' ? 'No skill presets will be used.' : 'EVA applies skills when relevant.'}
        control={<Segmented label="Skill mode" value={skills} onChange={v => setConfig({ skills_mode: v as SkillsMode })}
          options={SKILL_MODE_OPTIONS} />} />

      {modelCaps?.supports_reasoning !== false && (
        <SettingRow rowId="reasoning" title="Reasoning level" scope="New chats" help="How much EVA thinks before answering. What is offered depends on the model."
          control={<ReasoningPicker supports_reasoning={modelCaps?.supports_reasoning ?? true} levels={modelCaps?.reasoning_levels ?? null}
            canDisable={modelCaps?.reasoning_can_disable ?? null} value={config.reasoning} onChange={v => setConfig({ reasoning: v })} />} />
      )}

      <SettingRow rowId="plan-approval" title="Plan approval" scope="New chats" help="Pause multi-step executions for you to review and edit the plan before EVA runs it."
        control={<Switch label="Plan approval" checked={config.require_plan_approval ?? false} onCheckedChange={v => setConfig({ require_plan_approval: v })} />} />

      <SettingRow rowId="skip-steps" title="Skip completed steps" scope="New chats"
        help="If a step's work already accomplishes a later step, skip re-running it. EVA checks each step's own evidence against the steps planned right after it. When a later step's goal is already achieved, it's marked skipped instead of run again. It never skips a plan's final step. On by default."
        control={<Switch label="Skip completed steps" checked={config.pev_lookahead_skip_enabled ?? true} onCheckedChange={v => setConfig({ pev_lookahead_skip_enabled: v })} />} />

      <SettingRow rowId="step-limit" title="When a task reaches its step limit" scope="New chats"
        help={stepLimit === 'keep_going'
          ? 'EVA continues without asking. A long task can use a lot of time and model credit. You can stop it at any time, and a safety limit of 300 tool calls still applies.'
          : 'EVA limits how many tool calls a task can make in one go, to keep time and cost in check. It pauses at the limit and asks whether to continue.'}
        control={<Segmented label="When a task reaches its step limit" value={stepLimit} onChange={v => setConfig({ step_limit_mode: v as StepLimitMode })}
          options={[{ value: 'ask', label: 'Ask me' }, { value: 'keep_going', label: 'Keep going' }]} />} />

      <SettingRow rowId="step-extensions" title="Step extensions" scope="New chats" help="How many times EVA asks before stopping at the step limit. 0 means EVA stops at the limit and gives its best answer; it does not remove the limit. Keep going passes the limit even when this is 0."
        control={<Input type="number" min={0} max={10} aria-label="Step extensions" style={{ minWidth: 0, width: 80 }}
          value={config.max_step_extensions ?? 2}
          onChange={e => { const n = Math.max(0, Math.min(10, Math.round(Number(e.target.value) || 0))); setConfig({ max_step_extensions: n }) }} />} />
    </Page>
  )
}
