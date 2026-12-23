import { useSessionStore } from '@/store/sessionStore'
import type { ToolApprovalMode } from '@/types/api'
import ProtectedPathsEditor from '@/components/panels/ProtectedPathsEditor'
import { Segmented, SettingRow, Switch } from '@/ui'
import { getMaxAuthority, maxAuthorityToValue } from '../authority'
import { Page, Section } from '../Page'
import { APPROVAL_OPTIONS } from '@/lib/modeOptions'
import DeleteFilesRow from '../DeleteFilesRow'
import { DecisionAnalyzerForm, RiskGuardRow } from '../RiskSettings'

/** Settings > Permissions and safety: when EVA asks, how far it may go, and what it must never touch. */
export default function PermissionsPage() {
  const config = useSessionStore(s => s.config)
  const setConfig = useSessionStore(s => s.setConfig)

  const approval = config.tool_approval_mode ?? 'auto'
  const authority = getMaxAuthority(config.allowed_authorities)
  const policy = config.policy_approval_mode ?? 'always_ask'

  return (
    <Page title="Permissions and safety" lead="When EVA asks first, how far it may go, and what it must never touch." session>
      <SettingRow rowId="tool-approval" title="Tool approval" scope="New chats"
        help={approval === 'always_ask' ? 'Asks before every change or destructive action. Read-only tools run silently.' : approval === 'per_conversation' ? 'Asks once per conversation, then approves further actions for up to 7 days. Risky actions, protected files and changes outside your workspace still ask.' : 'Doesn’t ask before ordinary actions. Still asks about risky actions, protected files, changes outside your workspace and project rules.'}
        control={<Segmented label="Tool approval" value={approval} onChange={v => setConfig({ tool_approval_mode: v as ToolApprovalMode })}
          options={APPROVAL_OPTIONS} />} />

      <SettingRow rowId="allowed-authority" title="Allowed authority" scope="New chats"
        help={authority === 'destructive' ? 'All tools including destructive are permitted.' : authority === 'mutating' ? 'State-changing tools are permitted.' : 'Only read-only tools are permitted.'}
        control={<Segmented label="Allowed authority" value={authority} onChange={v => setConfig({ allowed_authorities: maxAuthorityToValue(v) })}
          options={[{ value: 'read_only', label: 'Read' }, { value: 'mutating', label: 'Mutating' }, { value: 'destructive', label: 'All' }]} />} />

      <SettingRow rowId="project-rules" block title="Changes to project rules" scope="New chats"
        help={<>
          policies.eva: the rules injected into every prompt of a project. {policy === 'auto' ? 'Changes are applied without asking.' : policy === 'per_conversation' ? 'One approval covers the rest of that conversation.' : 'Every change waits for your approval.'}{' '}
          When EVA changes a project's rules during a chat you are asked here. When the project memory or a daemon wants to change them and nobody can be asked, the change waits in the project until you approve or reject it.
        </>}
        control={<Segmented label="Changes to project rules" value={policy} onChange={v => setConfig({ policy_approval_mode: v as ToolApprovalMode })}
          options={[{ value: 'always_ask', label: 'Ask every time' }, { value: 'per_conversation', label: 'Ask once per conversation' }, { value: 'auto', label: 'Apply automatically' }]} />} />

      <SettingRow rowId="shell-safety" title="Shell safety" scope="New chats" help="Block all write & destructive shell commands."
        control={<Switch label="Shell safety" checked={config.shell_readonly ?? false} onCheckedChange={v => setConfig({ shell_readonly: v })} />} />

      <SettingRow rowId="pii-redaction" title="PII redaction" scope="New chats"
        help="Scrub emails, phone numbers, SSNs, and card numbers from your messages before they're sent. Applies to your message text before it's stored, journaled, or sent to the model: emails, phone numbers, SSNs, and credit card / bank account / passport / driver's license numbers are replaced with placeholders like <EMAIL_ADDRESS>. Names, locations, and dates are intentionally left alone."
        control={<Switch label="PII redaction" checked={config.pii_redaction_enabled ?? false} onCheckedChange={v => setConfig({ pii_redaction_enabled: v })} />} />

      <RiskGuardRow />

      <DeleteFilesRow />

      <Section title="Protected files" summary="files and folders EVA must never touch">
        <div data-row="protected-files"><ProtectedPathsEditor /></div>
      </Section>

      <Section title="Advanced: second opinion on risk" summary="ask a model or a service to rate calls too" defaultOpen={false}>
        <DecisionAnalyzerForm />
      </Section>
    </Page>
  )
}
