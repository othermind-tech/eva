import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Key, Settings, Sparkles } from 'lucide-react'
import { providersApi } from '@/api/tools'
import { useSessionStore } from '@/store/sessionStore'
import { useProviderBalance } from '@/hooks/useProviderBalance'
import { describeBalance } from '@/lib/balance'
import { chatReadyProviderOptions, modelOptions } from '@/lib/providers'
import { useSettings } from '@/settings/settingsStore'
import { Button, Chip, Combobox, Popover } from '@/ui'

/**
 * The model chip in the composer: shows the model in use and lets you switch provider and model for new messages without opening Settings
 * (the default stays in Settings > Models and providers). Providers that still need a key are listed with an "Add key" button that opens
 * Settings > API keys with that provider chosen.
 */
export default function ModelChip({ disabled }: { disabled?: boolean }) {
  const config = useSessionStore(s => s.config)
  const setConfig = useSessionStore(s => s.setConfig)
  const openSettings = useSettings(s => s.openSettings)
  const [open, setOpen] = useState(false)

  const { data: providers = [], isLoading: providersLoading } = useQuery({ queryKey: ['providers'], queryFn: providersApi.list, staleTime: 30_000, enabled: open })
  const { data: models, isLoading: modelsLoading } = useQuery({
    queryKey: ['provider-models', config.provider],
    queryFn: () => providersApi.getModels(config.provider!),
    enabled: open && !!config.provider,
    staleTime: 60_000,
    retry: 0,
  })
  const { data: balance, isError: balanceFailed } = useProviderBalance(config.provider)
  const balanceView = balance ? describeBalance(balance, balanceFailed) : null

  const short = config.model ? config.model.replace(/^(claude-|gpt-|gemini-)/, '').replace(/-\d{4}-\d{2}-\d{2}$/, '') : config.provider ?? 'No model'
  const needKey = providers.filter(p => !p.is_configured && !p.is_local)

  return (
    <Popover open={open} onOpenChange={setOpen} side="top" align="start" width={340}
      trigger={<Chip expanded={open} disabled={disabled} aria-label="Model" title={config.provider ? `${config.provider} / ${config.model}` : 'No model'}><Sparkles size={13} aria-hidden /> <span className="u-mono">{short}</span></Chip>}>
      <div className="u-pop-form">
        <b className="u-pop-head">Active Model</b>
        <label className="u-fg">
          <span className="u-gl">Provider</span>
          <Combobox label="Provider" value={config.provider ?? ''} loading={providersLoading} placeholder="select provider"
            options={chatReadyProviderOptions(providers, providersLoading ? undefined : config.provider)}
            onChange={v => setConfig({ provider: v as never, model: '' })} />
        </label>
        <label className="u-fg">
          <span className="u-gl">Model</span>
          <Combobox label="Model" value={config.model ?? ''} loading={modelsLoading} disabled={!config.provider} placeholder="select model"
            options={modelOptions(models?.models.filter(m => m.active) ?? [], config.model, !modelsLoading)}
            onChange={v => setConfig({ model: v })} />
        </label>
        {balanceView && <div className="u-row u-faint"><span>Balance</span><span className="u-mono" style={{ marginLeft: 'auto' }}>{balanceView.headline}{balanceView.outOfDate ? ' (old)' : ''}</span></div>}
        {needKey.length > 0 && (
          <div className="u-fg">
            <span className="u-gl">Need an API key</span>
            <div style={{ maxHeight: 130, overflow: 'auto' }}>
              {needKey.map(p => (
                <div key={p.provider} className="u-row" style={{ padding: '2px 0' }}>
                  <span className="u-grow u-trunc">{p.display_name}</span>
                  <Button size="sm" onClick={() => { setOpen(false); openSettings('keys', { keyProvider: p.provider }) }}><Key size={12} /> Add key</Button>
                </div>
              ))}
            </div>
          </div>
        )}
        <button type="button" className="u-link u-row" style={{ textDecoration: 'none' }} onClick={() => { setOpen(false); openSettings('models') }}><Settings size={13} /> Change Settings</button>
      </div>
    </Popover>
  )
}
