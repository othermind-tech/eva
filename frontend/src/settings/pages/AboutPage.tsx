import { lazy, Suspense, useEffect, useState } from 'react'
import { BookOpen, ShieldCheck, Sparkles } from 'lucide-react'
import { useChatStore } from '@/store/chatStore'
import { Button, SettingRow, Switch } from '@/ui'
import { useLoginItem } from '@/hooks/useLoginItem'
import { SUPPORT_EMAIL, PUBLIC_REPO_URL } from '@/lib/edition'
import { isStoreBuild } from '@/lib/storeBuild'
import { useHasChangelog, useHasPrivacyPolicy } from '@/hooks/useHasChangelog'
import { useSettings } from '../settingsStore'
import { Page } from '../Page'

const PrivacyDialog = lazy(() => import('../PrivacyDialog'))

/** Settings > About: the version, what changed, where the documentation is, and (Windows desktop app) whether EVA starts when you sign in. */
export default function AboutPage() {
  const [version, setVersion] = useState<string | null>(null)
  const setShowWhatsNew = useChatStore(s => s.setShowWhatsNew)
  const setViewDocs = useChatStore(s => s.setViewDocs)
  const setViewWelcome = useChatStore(s => s.setViewWelcome)
  const close = useSettings(s => s.close)
  const login = useLoginItem()
  const hasChangelog = useHasChangelog()
  const hasPrivacy = useHasPrivacyPolicy()
  const [showPrivacy, setShowPrivacy] = useState(false)
  useEffect(() => { window.electronAPI?.getVersion?.().then((v: string) => setVersion(v)).catch(() => {}) }, [])

  return (
    <Page title="About" lead="EVA, the Extensively Versatile AI Agent for the desktop.">
      {/* a packaged (MSIX) install says so here (it also tells it apart from the regular install) and who updates it */}
      <SettingRow rowId="version" title="Version" help={isStoreBuild() ? 'The version of the app you are running. The Microsoft Store updates it.' : 'The version of the app you are running.'}
        control={<span className="u-mono">{version ?? 'development build'}{isStoreBuild() && ' · Microsoft Store'}</span>} />
      {login.supported && (
        // Windows desktop app only (the row does not exist elsewhere): the desktop app registers or removes the sign-in entry
        <SettingRow rowId="start-at-sign-in" title="Start EVA when I sign in" scope="This computer"
          help={<>EVA starts in the tray when you sign in to Windows, so your scheduled daemons run. It does not wake or start the computer; a time missed while the computer was off runs once when EVA starts (up to 7 days back).{login.error && <> <span style={{ color: 'var(--bad)' }}>{login.error}</span></>}</>}
          control={<Switch label="Start EVA when I sign in" checked={login.enabled} disabled={login.busy} onCheckedChange={v => { void login.set(v) }} />} />
      )}
      {hasChangelog && (
        // a build without release notes has no such row
        <SettingRow rowId="whats-new" title="What’s new" help="See what changed in this version."
          control={<Button onClick={() => { setShowWhatsNew(version ?? '') }}><Sparkles size={14} /> What’s new</Button>} />
      )}
      <SettingRow rowId="docs" title="Documentation" help="Guides for every part of EVA."
        control={<Button onClick={() => { close(); setViewDocs() }}><BookOpen size={14} /> Open documentation</Button>} />
      {hasPrivacy && (
        // each edition ships its own docs/PRIVACY.md; an edition without one has no such row
        <SettingRow rowId="privacy" title="Privacy policy" help="What EVA keeps on your computer, what it sends out, and how you can remove it. The current policy is also published at the address below."
          control={(
            // the address is plain text, not a link: nothing here opens a browser; it can be selected and copied
            <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 6 }}>
              <Button onClick={() => setShowPrivacy(true)}><ShieldCheck size={14} /> Read the privacy policy</Button>
              <span className="u-mono u-faint" style={{ userSelect: 'text', fontSize: 12 }}>{PUBLIC_REPO_URL}</span>
            </div>
          )} />
      )}
      {SUPPORT_EMAIL && (
        // plain text, not a link: nothing here opens a mail program or a browser; the address can be selected and copied
        <SettingRow rowId="support" title="Support" help="Questions or a problem? Write to this address."
          control={<span className="u-mono" style={{ userSelect: 'text' }}>{SUPPORT_EMAIL}</span>} />
      )}
      <SettingRow rowId="welcome" title="Welcome" help="The introduction that appears the first time you sign in."
        control={<Button onClick={() => { close(); setViewWelcome() }}>Show the welcome page</Button>} />
      {showPrivacy && <Suspense fallback={null}><PrivacyDialog onClose={() => setShowPrivacy(false)} /></Suspense>}
    </Page>
  )
}
