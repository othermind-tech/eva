import { useEffect, useState } from 'react'
import { BookOpen, ChevronUp, Download, FolderArchive, HardDrive, LogOut, Plug2, RefreshCw, Settings, Sparkles } from 'lucide-react'
import { authApi } from '@/api/auth'
import { useAuthStore } from '@/store/authStore'
import { useChatStore } from '@/store/chatStore'
import { useSettings } from '@/settings/settingsStore'
import { useUpdateStore } from '@/store/updateStore'
import { isStoreBuild } from '@/lib/storeBuild'
import { useHasChangelog } from '@/hooks/useHasChangelog'
import { cn } from '@/lib/utils'
import { Menu, MenuHead, MenuItem, MenuSeparator } from '@/ui'
import type { ServerState } from './useServerStatus'

const STATUS_TEXT: Record<ServerState, string> = { connecting: 'Connecting to server…', ok: 'Server connected', down: 'Server connection error' }

/** The account button at the bottom of the sidebar: avatar with a status ring and dot, and the account menu (no sub-menus). */
export default function AccountMenu({ server, onNavigate, onCapabilities }: { server: ServerState; onNavigate?: () => void; onCapabilities: () => void }) {
  const username = useAuthStore(s => s.username)
  const clearAuth = useAuthStore(s => s.clearAuth)
  const openSettings = useSettings(s => s.openSettings)
  const setViewDocs = useChatStore(s => s.setViewDocs)
  const setViewLibrary = useChatStore(s => s.setViewLibrary)
  const setViewStorage = useChatStore(s => s.setViewStorage)
  const setShowWhatsNew = useChatStore(s => s.setShowWhatsNew)
  const showWhatsNew = useChatStore(s => s.showWhatsNew)
  const updateStatus = useUpdateStore(s => s.status)
  const updatePercent = useUpdateStore(s => s.percent)
  const [version, setVersion] = useState<string | null>(null)
  const hasChangelog = useHasChangelog()
  const [pulse, setPulse] = useState(false)
  const [wasOpen, setWasOpen] = useState(false)

  useEffect(() => { window.electronAPI?.getVersion?.().then((v: string) => setVersion(v)).catch(() => {}) }, [])
  // Pulse the avatar for 3 s after What's New is dismissed: it shows where the changelog lives.
  useEffect(() => {
    if (wasOpen && !showWhatsNew) { setPulse(true); const t = setTimeout(() => setPulse(false), 3000); setWasOpen(false); return () => clearTimeout(t) }
    setWasOpen(showWhatsNew)
  }, [showWhatsNew, wasOpen])

  const logout = async () => { try { await authApi.logout() } catch { /* sign out locally even if the server call fails */ } clearAuth() }
  const go = (fn: () => void) => () => { fn(); onNavigate?.() }
  const dot = server === 'ok' ? 'u-ok' : server === 'down' ? 'u-bad' : 'u-warn'

  return (
    <div className="u-sb-foot">
      <Menu side="top" align="start" width={260} trigger={
        <button type="button" className="u-acct" aria-label="Account menu">
          <span className={cn('u-avatar', `u-ring-${server}`)}>
            {pulse && <span className="u-ping" aria-hidden />}
            {(username?.[0] ?? '?').toUpperCase()}
            <span className={cn('u-dot', dot)} aria-hidden />
          </span>
          <span className="u-grow" style={{ textAlign: 'left' }}>
            <div className="u-nm">{username ?? 'User'}</div>
            <div className="u-st">{STATUS_TEXT[server]}</div>
          </span>
          <ChevronUp size={14} aria-hidden />
        </button>
      }>
        <MenuHead><div className="u-em">{username ?? 'User'}</div><div className="u-faint" style={{ fontSize: 'var(--fs-xs)' }}>{STATUS_TEXT[server]}</div></MenuHead>
        <MenuSeparator />
        <MenuItem icon={<Settings size={15} />} onSelect={go(() => openSettings())}>Settings</MenuItem>
        <MenuItem icon={<Plug2 size={15} />} onSelect={go(onCapabilities)}>Capabilities</MenuItem>
        <MenuItem icon={<FolderArchive size={15} />} onSelect={go(() => setViewLibrary())}>File library</MenuItem>
        <MenuItem icon={<HardDrive size={15} />} onSelect={go(() => setViewStorage())}>Storage and cleanup</MenuItem>
        <MenuSeparator />
        <MenuItem icon={<BookOpen size={15} />} onSelect={go(() => setViewDocs())}>Documentation</MenuItem>
        {hasChangelog && <MenuItem icon={<Sparkles size={15} />} onSelect={() => setShowWhatsNew(version ?? '')}>What’s new</MenuItem>}
        {updateStatus !== 'idle' && !isStoreBuild() && (
          <MenuItem icon={updateStatus === 'downloading' ? <Download size={15} /> : <RefreshCw size={15} />}
            disabled={updateStatus !== 'ready'} onSelect={() => window.electronAPI?.installUpdate()}
            trailing={updateStatus === 'downloading' ? (updatePercent > 0 ? `${Math.round(updatePercent)}%` : 'Starting…') : undefined}>
            {updateStatus === 'ready' ? 'Restart to update' : 'Downloading update'}
          </MenuItem>
        )}
        <MenuSeparator />
        <MenuItem danger icon={<LogOut size={15} />} onSelect={logout}>Log out</MenuItem>
      </Menu>
    </div>
  )
}
