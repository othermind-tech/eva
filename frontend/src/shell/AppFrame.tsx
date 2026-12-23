import { Suspense, lazy, useEffect, useState, type CSSProperties, type ReactNode } from 'react'
import { ApprovalGate } from '@/components/approval/ApprovalGate'
import { ErrorBoundary } from '@/components/ui/ErrorBoundary'
import PreviewPanel from '@/components/chat/PreviewPanel'
import ProviderRequiredModal from '@/components/common/ProviderRequiredModal'
import { useSettings, type SettingsCategory } from '@/settings/settingsStore'
import { useChatStore } from '@/store/chatStore'
import { useUiStore } from '@/store/uiStore'
import { useEventStream } from '@/hooks/useEventStream'
import { useUpdateEvents } from '@/hooks/useUpdateEvents'
import { useCloseGuard } from '@/hooks/useCloseGuard'
import { AlertHost } from '@/ui'
import { useNotificationStore } from '@/store/notificationStore'
import RightPanel, { type PanelTab } from './RightPanel'
import { usePanelRequest } from '@/store/panelStore'
import CapsLayout, { CAPABILITY_MODES } from './CapsNav'
import { WorkspaceCtx } from './context'
import Sidebar, { type SidebarMode } from './Sidebar'
import TopBar from './TopBar'
import { useServerStatus } from './useServerStatus'
import { useAlertSources } from './useAlertSources'
import { useStartupDiskCheck } from './diskAlert'
import { useDaemonApprovalAlerts } from '@/hooks/useDaemonApprovals'
import { useChatApprovalAlerts } from '@/hooks/useChatApprovalAlerts'

/**
 * The application frame.
 * Layout: sidebar | main (top bar + the current screen) | right panel (Alerts, on demand). Below 900px the sidebar is a drawer and the panel slides over.
 * Everything the old AppShell mounted for the whole session is still mounted here: event stream, update events, close guard, approvals,
 * notifications, preview, profile, What's New and provider-required dialogs.
 */
// Loaded the first time they are needed.
const SettingsDialog = lazy(() => import('@/settings/SettingsDialog'))
const WhatsNewModal = lazy(() => import('@/components/welcome/WhatsNewModal'))

export default function AppFrame({ children }: { children: ReactNode }) {
  const [mode, setMode] = useState<SidebarMode>('chat')
  const [navOpen, setNavOpen] = useState(false)
  // On a wide window the sidebar can be hidden and shown again (remembered on this computer); on a narrow one it is the drawer above.
  const [collapsed, setCollapsed] = useState(() => { try { return localStorage.getItem('eva_ui_sidebar_collapsed') === '1' } catch { return false } })
  const setCollapsedSaved = (v: boolean) => { setCollapsed(v); try { localStorage.setItem('eva_ui_sidebar_collapsed', v ? '1' : '0') } catch { /* not remembered in private mode */ } }
  const openNav = () => { setCollapsedSaved(false); setNavOpen(true) }
  const collapseNav = () => { if (window.matchMedia('(min-width: 900px)').matches) setCollapsedSaved(true); else setNavOpen(false) }
  // The right-hand panel: Preview (kept in the chat store) or Alerts / Notifications / Activity (one tab at a time).
  const [panelTab, setPanelTab] = useState<PanelTab | null>(null)
  const markAllRead = useNotificationStore(s => s.markAllRead)

  const approval = useChatStore(s => s.approval)
  const viewMode = useChatStore(s => s.viewMode)
  const previewOpen = useChatStore(s => s.previewOpen)
  const setPreviewOpen = useChatStore(s => s.setPreviewOpen)
  const setViewMCP = useChatStore(s => s.setViewMCP)
  const profileModalTab = useUiStore(s => s.profileModalTab)
  const closeProfileModal = useUiStore(s => s.closeProfileModal)
  const openSettings = useSettings(s => s.openSettings)
  const settingsOpen = useSettings(s => s.open)
  const showWhatsNew = useChatStore(s => s.showWhatsNew)
  const [settingsSeen, setSettingsSeen] = useState(false)
  useEffect(() => { if (settingsOpen) setSettingsSeen(true) }, [settingsOpen])

  useEventStream()
  useUpdateEvents()
  useCloseGuard()
  const server = useServerStatus()
  useAlertSources()
  useStartupDiskCheck(server === 'ok')
  useDaemonApprovalAlerts()   // a daemon run that waits for the user's answer (Q-15)
  useChatApprovalAlerts()     // a chat that waits while the user is somewhere else

  // The sidebar list follows the screen: opening a project (from anywhere) shows the projects list, returning to a chat shows the chat list.
  useEffect(() => {
    if (viewMode === 'projects') setMode('projects')
    else if (viewMode === 'conversation') setMode('chat')
  }, [viewMode])

  // Older entry points still ask for "the profile modal" through the ui store ('profile', 'providers', 'account'): they now open the matching Settings page.
  useEffect(() => {
    if (profileModalTab === null) return
    const target: Record<string, SettingsCategory> = { profile: 'account', providers: 'models', account: 'keys' }
    openSettings(target[profileModalTab] ?? 'account')
    closeProfileModal()
  }, [profileModalTab, openSettings, closeProfileModal])

  const panelKind: 'preview' | 'tabs' | null = previewOpen ? 'preview' : panelTab ? 'tabs' : null
  const showTab = (tab: PanelTab | null) => { if (tab) setPreviewOpen(false); setPanelTab(tab); if (tab === 'notifications') markAllRead() }
  const toggleTab = (tab: PanelTab) => showTab(panelTab === tab && !previewOpen ? null : tab)
  // a component outside the shell (the strip above the composer) asks for a tab: the request is read when it arrives, not on every render
  useEffect(() => usePanelRequest.subscribe(state => {
    if (!state.request) return
    const { tab } = state.request
    state.clear()
    useChatStore.getState().setPreviewOpen(false)
    setPanelTab(tab)
  }), [])

  const caps = CAPABILITY_MODES.has(viewMode)
  const body = caps ? <CapsLayout>{children}</CapsLayout> : children

  return (
    <div className="u-app" data-right={panelKind ? '1' : '0'} data-nav={navOpen ? '1' : '0'} data-collapsed={collapsed ? '1' : '0'} style={{ height: '100%', ...(previewOpen ? ({ '--panel-w': 'min(560px, 45vw)' } as CSSProperties) : {}) }}>
      <ErrorBoundary label="Panel error">
        <Sidebar mode={mode} onMode={setMode} server={server} onClose={() => setNavOpen(false)} onCollapse={collapseNav} onCapabilities={() => setViewMCP()} />
      </ErrorBoundary>
      {navOpen && <div className="u-nav-scrim" onClick={() => setNavOpen(false)} aria-hidden />}

      <main className="u-main" style={{ display: 'flex', flexDirection: 'column' }}>
        <TopBar
          onOpenNav={openNav}
          panelTab={previewOpen ? null : panelTab}
          onTogglePanel={toggleTab}
        />
        <div className="u-view-host">
          <ErrorBoundary label="Chat error">
            <WorkspaceCtx.Provider value={openNav}>{body}</WorkspaceCtx.Provider>
          </ErrorBoundary>
        </div>
      </main>

      {/* One right-hand panel, shared by Preview and the tabs (Alerts, Notifications, Activity): opening one closes the other. */}
      <aside className="u-panel" aria-label={panelKind === 'preview' ? 'Preview' : 'Panel'}>
        {panelKind === 'preview' && <PreviewPanel open onClose={() => setPreviewOpen(false)} />}
        {panelKind === 'tabs' && panelTab && <RightPanel tab={panelTab} onTab={showTab} onClose={() => setPanelTab(null)} />}
      </aside>

      {/* a chat's own tool question is a card in the conversation (InlineToolApproval); the rest is a dialog */}
      {approval.status !== 'idle' && !(approval.status === 'tool' && approval.inline) && <ApprovalGate />}
      <Suspense fallback={null}>
        {(settingsOpen || settingsSeen) && <SettingsDialog />}
        {showWhatsNew && <WhatsNewModal />}
      </Suspense>
      <ProviderRequiredModal />
      <AlertHost />
    </div>
  )
}
