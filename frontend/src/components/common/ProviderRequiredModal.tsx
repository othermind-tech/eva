import { AlertTriangle } from 'lucide-react'
import { useUiStore } from '@/store/uiStore'
import { useSettings } from '@/settings/settingsStore'
import { Button, Dialog } from '@/ui'

/**
 * Shown whenever a user tries to send/trigger/enhance without a configured provider (Section 82 / V6.22: EVA has no hardcoded default
 * provider). Shared by MessageInput (conversation/agent/daemon sends) and SystemPromptField (enhance) via uiStore's providerRequiredOpen flag.
 * "Configure" opens Settings > Models and providers.
 */
export default function ProviderRequiredModal() {
  const open = useUiStore(s => s.providerRequiredOpen)
  const closeProviderRequired = useUiStore(s => s.closeProviderRequired)
  const openSettings = useSettings(s => s.openSettings)

  return (
    <Dialog open={open} onOpenChange={o => { if (!o) closeProviderRequired() }} title="Provider Required" icon={<AlertTriangle size={14} />} tone="warn" width={440}
      footer={<>
        <span className="u-grow" />
        <Button onClick={closeProviderRequired}>Close</Button>
        <Button variant="primary" onClick={() => { closeProviderRequired(); openSettings('models') }}>Configure</Button>
      </>}>
      <p style={{ margin: 0, color: 'var(--text-2)' }}>Please configure at least one provider to proceed.</p>
    </Dialog>
  )
}
