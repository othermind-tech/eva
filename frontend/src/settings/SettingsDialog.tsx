import { useMemo, useState, type ReactNode } from 'react'
import { useHasChangelog, useHasPrivacyPolicy } from '@/hooks/useHasChangelog'
import * as RDialog from '@radix-ui/react-dialog'
import { ArrowLeft, Search, X } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Dialog, IconButton, SearchBox } from '@/ui'
import { CATEGORIES, INDEX } from './catalog'
import { useSettings, type SettingsCategory } from './settingsStore'
import AboutPage from './pages/AboutPage'
import AccountPage from './pages/AccountPage'
import AppearancePage from './pages/AppearancePage'
import BehaviourPage from './pages/BehaviourPage'
import KeysPage from './pages/KeysPage'
import MemoryPage from './pages/MemoryPage'
import ModelsPage from './pages/ModelsPage'
import PermissionsPage from './pages/PermissionsPage'
import { useLoginItem } from '@/hooks/useLoginItem'
import UsagePage from './pages/UsagePage'

const PAGES: Record<SettingsCategory, () => ReactNode> = {
  account: () => <AccountPage />, usage: () => <UsagePage />, appearance: () => <AppearancePage />, models: () => <ModelsPage />, keys: () => <KeysPage />,
  behaviour: () => <BehaviourPage />, permissions: () => <PermissionsPage />, memory: () => <MemoryPage />, about: () => <AboutPage />,
}

/**
 * The Settings window: categories on the left (with search across every setting), the chosen page on the right.
 * Below 900px it shows the list first and the page second, with a back button. Esc or the close button closes it.
 */
export default function SettingsDialog() {
  const { open, category, detail, setCategory, setDetail, close, openSettings } = useSettings()
  const [query, setQuery] = useState('')
  const login = useLoginItem()
  const hasChangelog = useHasChangelog()
  const hasPrivacy = useHasPrivacyPolicy()

  const q = query.trim().toLowerCase()
  const results = useMemo(() => {
    if (!q) return []
    return INDEX.filter(r => (!r.desktopOnly || login.supported) && (r.rowId !== 'whats-new' || hasChangelog) && (r.rowId !== 'privacy' || hasPrivacy) && `${r.title} ${r.words ?? ''} ${CATEGORIES.find(c => c.id === r.category)?.label ?? ''}`.toLowerCase().includes(q)).slice(0, 12)
  }, [q, login.supported, hasChangelog, hasPrivacy])

  const current = CATEGORIES.find(c => c.id === category)

  return (
    <Dialog open={open} onOpenChange={o => { if (!o) { close(); setQuery('') } }} title="Settings" description="Account, appearance, models, keys and behaviour" size="full" bare>
      <div className="u-modal" data-detail={detail ? '1' : '0'}>
        <div className="u-modal-head">
          <RDialog.Title asChild><span className="u-grow" style={{ fontWeight: 600 }}>Settings</span></RDialog.Title>
          <RDialog.Close asChild><IconButton label="Close settings"><X size={16} /></IconButton></RDialog.Close>
        </div>
        <div className="u-modal-body">
          <nav className="u-set-nav" aria-label="Settings categories">
            <SearchBox icon={<Search size={14} />} placeholder="Search settings" aria-label="Search settings" value={query} onChange={e => setQuery(e.target.value)} />
            {q ? (
              <div style={{ marginTop: 10 }}>
                <div className="u-res-group">{results.length} result{results.length === 1 ? '' : 's'}</div>
                {results.map(r => (
                  <button key={`${r.category}-${r.rowId}-${r.title}`} type="button" className="u-item" onClick={() => { openSettings(r.category, { row: r.rowId || null }); setQuery('') }}>
                    <span className="u-grow"><span>{r.title}</span><span className="u-faint" style={{ display: 'block', fontSize: 'var(--fs-xs)' }}>{CATEGORIES.find(c => c.id === r.category)?.label}</span></span>
                  </button>
                ))}
                {results.length === 0 && <div className="u-faint" style={{ padding: 10, fontSize: 'var(--fs-sm)' }}>Nothing matches “{query}”</div>}
              </div>
            ) : (
              <div style={{ marginTop: 10 }}>
                {CATEGORIES.map((c, i) => (
                  <div key={c.id}>
                    {i > 0 && CATEGORIES[i - 1].group !== c.group && <div className="u-grp-sep" />}
                    <button type="button" className="u-item" aria-current={category === c.id || undefined} onClick={() => setCategory(c.id)}>
                      <c.icon size={15} aria-hidden /> {c.label}
                    </button>
                  </div>
                ))}
              </div>
            )}
          </nav>
          <section className={cn('u-set-main')} aria-label={current?.label}>
            <button type="button" className="u-btn u-ghost u-back" onClick={() => setDetail(false)}><ArrowLeft size={14} /> All settings</button>
            {PAGES[category]()}
          </section>
        </div>
      </div>
    </Dialog>
  )
}
