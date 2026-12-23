import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, ChevronDown, ChevronRight, FolderArchive, Loader2, RefreshCw, Trash2 } from 'lucide-react'
import { storageApi } from '@/api/storage'
import { serverTime } from '@/lib/serverTime'
import { formatBytes, formatDate } from '@/lib/utils'
import { syncDiskAlert } from '@/shell/diskAlert'
import { useChatStore } from '@/store/chatStore'
import type { AccountStorage, ClearKind, ClearRequest, ProjectStorage, StorageSector } from '@/types/api'
import { Badge, Button, Input, List, ListRow } from '@/ui'
import ClearDialog from './ClearDialog'
import { errText, sizeText } from './format'

// H-01 — where the space goes. `GET /storage` walks the disk, so it runs when this tab opens and on Refresh, never on a timer.
// The sectors are drawn as one bar: only what is inside EVA's storage counts (a project in the user's own folder is listed apart and is not in the total).
// Colour alone never carries the meaning: every segment is in the list under the bar with its name and size.

const SHADES = [100, 78, 58, 42, 30, 20, 14, 9]   // accent strength per sector, from the biggest down

/** Sectors that can be cleared, and what clearing them means. */
const CLEARABLE: Record<string, { kind: ClearKind; what: string }> = {
  scratch:        { kind: 'scratch',        what: 'working files' },
  restore_points: { kind: 'restore_points', what: 'restore points' },
}

/** The account's storage, or with `projectId` the storage of that one project (clearing then stays inside it). */
export default function StorageOverview({ projectId }: { projectId?: string }) {
  const setViewLibrary = useChatStore(s => s.setViewLibrary)
  const { data, isLoading, isError, error, refetch, isFetching } = useQuery<AccountStorage | ProjectStorage>({
    queryKey: projectId ? ['storage-project', projectId] : ['storage-account'],
    queryFn: () => (projectId ? storageApi.project(projectId) : storageApi.account()),
    staleTime: 0, refetchOnWindowFocus: false,
  })
  const account = data && 'app' in data ? data : null     // only the account view has the project list, the database and the logs
  useEffect(() => { syncDiskAlert(data?.disk) }, [data])   // the card on the main screen follows what was just measured
  const [clear, setClear] = useState<{ title: string; req: ClearRequest } | null>(null)
  const [days, setDays] = useState<Record<string, string>>({ scratch: '30', restore_points: '30' })
  const [open, setOpen] = useState<string | null>(null)

  const inside = (data?.sectors ?? []).filter(s => !s.external).sort((a, b) => b.bytes - a.bytes)
  const outside = (data?.sectors ?? []).filter(s => s.external)
  const projectsBytes = (account?.projects ?? []).reduce((n, p) => n + p.bytes, 0)
  const sectorsBytes = inside.reduce((n, s) => n + s.bytes, 0)
  const appBytes = (account?.app.database_bytes ?? 0) + (account?.app.logs_bytes ?? 0)
  const total = Math.max((data?.total_bytes ?? 0) + appBytes, sectorsBytes + projectsBytes + appBytes, 1)
  const segments = [...inside.filter(s => s.bytes > 0).map((s, i) => ({ key: s.key, label: s.label, bytes: s.bytes, shade: SHADES[Math.min(i, SHADES.length - 1)] })),
    ...(projectsBytes > 0 ? [{ key: '__projects', label: 'Projects', bytes: projectsBytes, shade: 6 }] : []),
    ...(appBytes > 0 ? [{ key: '__app', label: 'Database and logs', bytes: appBytes, shade: 36 }] : [])]

  const startClear = (s: StorageSector, convId?: string, title?: string) => {
    const c = CLEARABLE[s.key]; if (!c) return
    if (convId) { setClear({ title: title ?? 'Clear this chat?', req: { what: [c.kind], conversation_ids: [convId] } }); return }
    const n = Number(days[s.key])
    if (!Number.isFinite(n) || n < 1) return
    setClear({ title: `Clear ${c.what} older than ${n} days?`, req: { what: [c.kind], older_than_days: Math.floor(n), ...(projectId ? { project_id: projectId } : {}) } })
  }

  return (
    <div className="u-stor">
      <div className="u-stor-bar-head">
        <span className="u-help">{data ? `Measured ${formatDate(serverTime(data.measured_at).toISOString())}` : 'Measuring…'}{data?.truncated ? ' · some folders are very large, so some numbers are at least that much' : ''}</span>
        <span className="u-grow" />
        <Button size="sm" onClick={() => { void refetch() }} disabled={isFetching}>{isFetching ? <Loader2 size={13} className="u-spin" /> : <RefreshCw size={13} />} Refresh</Button>
      </div>

      {isLoading && <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> Measuring what EVA stores. This can take a few seconds.</p>}
      {isError && <div className="u-inline-note u-bad" role="alert">{errText(error, 'Could not measure storage.')} <Button size="sm" onClick={() => { void refetch() }}>Try again</Button></div>}

      {data && (
        <>
          {data.disk.below_floor && (
            <div className="u-inline-note u-bad" role="alert">
              <AlertTriangle size={14} aria-hidden />
              <span>Only {formatBytes(data.disk.free_bytes)} is free. EVA needs at least {formatBytes(data.disk.floor_bytes)} free, and will not start uploads, file tools or shell commands until then. Clear something below, or use Clean up{projectId ? ' on the Storage and cleanup page' : ''}.</span>
            </div>
          )}

          {account
            ? <div className="u-stor-total">EVA’s data uses <b>{sizeText(account.total_bytes + appBytes, account.truncated)}</b> on disk</div>
            : <div className="u-stor-total"><b>{sizeText(data.total_bytes, data.truncated)}</b> <span className="u-help">is what EVA stores for this project</span></div>}
          <div className="u-stor-bar" role="img" aria-label={`Storage by kind: ${segments.map(s => `${s.label} ${formatBytes(s.bytes)}`).join(', ')}`}>
            {segments.map(s => <span key={s.key} className="u-stor-seg" title={`${s.label}: ${formatBytes(s.bytes)}`} style={{ width: `${Math.max((s.bytes / total) * 100, 0.6)}%`, background: `color-mix(in srgb, var(--accent) ${s.shade}%, var(--surface-3))` }} />)}
          </div>

          <List>
            {inside.map((s, i) => {
              const c = CLEARABLE[s.key]
              const isOpen = open === s.key
              const expandable = s.top.length > 0
              return (
                <div key={s.key} className="u-stor-item">
                  <ListRow>
                    <span className="u-stor-dot" style={{ background: `color-mix(in srgb, var(--accent) ${SHADES[Math.min(i, SHADES.length - 1)]}%, var(--surface-3))` }} aria-hidden />
                    {expandable
                      ? <button type="button" className="u-script-head u-grow" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : s.key)}>
                          <span className="u-i" aria-hidden>{isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</span>
                          <span className="u-grow"><span className="u-t u-block">{s.label}</span>{s.note && <span className="u-d u-block">{s.note}</span>}</span>
                        </button>
                      : <div className="u-grow"><div className="u-t">{s.label}</div>{s.note && <div className="u-d">{s.note}</div>}</div>}
                    <span className="u-d">{s.files} {s.files === 1 ? 'file' : 'files'}</span>
                    <b className="u-stor-size">{sizeText(s.bytes, s.truncated)}</b>
                    {s.key === 'uploads' && <Button size="sm" onClick={() => setViewLibrary()}><FolderArchive size={13} /> Open file library</Button>}
                  </ListRow>
                  {c && s.bytes > 0 && (
                    <div className="u-stor-act">
                      <span className="u-help">Clear {c.what} not touched for</span>
                      <Input className="u-risk-time" type="number" min={1} aria-label={`Days for ${c.what}`} value={days[s.key] ?? '30'} onChange={e => setDays(d => ({ ...d, [s.key]: e.target.value }))} />
                      <span className="u-help">days</span>
                      <Button size="sm" onClick={() => startClear(s)}><Trash2 size={13} /> Clear…</Button>
                    </div>
                  )}
                  {isOpen && (
                    <div className="u-stor-top">
                      <p className="u-help">The biggest chats in this part.</p>
                      {s.top.map(t => (
                        <div key={t.id} className="u-stor-toprow">
                          <span className="u-grow u-lib-name">{t.name || 'Untitled chat'}</span>
                          <span className="u-d">{formatBytes(t.bytes)}</span>
                          {c && <Button size="sm" onClick={() => startClear(s, t.id, `Clear the ${c.what} of “${t.name || 'Untitled chat'}”?`)}><Trash2 size={13} /> Clear…</Button>}
                        </div>
                      ))}
                      {!c && <p className="u-help">To remove a chat, delete it from its menu in the chat list.</p>}
                    </div>
                  )}
                </div>
              )
            })}
            {account && appBytes > 0 && (
              <div className="u-stor-item">
                <ListRow>
                  <span className="u-stor-dot" style={{ background: 'color-mix(in srgb, var(--accent) 36%, var(--surface-3))' }} aria-hidden />
                  <div className="u-grow"><div className="u-t">Database and logs</div><div className="u-d">Database {formatBytes(account.app.database_bytes)}, logs {formatBytes(account.app.logs_bytes)}. Shared by everyone who uses this installation.</div></div>
                  <b className="u-stor-size">{formatBytes(appBytes)}</b>
                </ListRow>
              </div>
            )}
          </List>

          {account && account.projects.length > 0 && (
            <>
              <h2 className="u-stor-h">Projects</h2>
              <List>
                {account.projects.map(p => (
                  <ListRow key={p.project_id}>
                    <div className="u-grow"><div className="u-t">{p.name}</div>{p.external_bytes > 0 && <div className="u-d">plus {formatBytes(p.external_bytes)} in your own folder (not EVA’s storage)</div>}</div>
                    {p.status !== 'active' && <Badge>{p.status}</Badge>}
                    <b className="u-stor-size">{formatBytes(p.bytes)}</b>
                  </ListRow>
                ))}
              </List>
            </>
          )}

          {outside.length > 0 && (
            <>
              <h2 className="u-stor-h">In your own folders</h2>
              <p className="u-help">Not EVA’s storage and not in the total above.</p>
              <List>
                {outside.map(s => <ListRow key={s.key}><div className="u-grow"><div className="u-t">{s.label}</div>{s.note && <div className="u-d">{s.note}</div>}</div><b className="u-stor-size">{sizeText(s.bytes, s.truncated)}</b></ListRow>)}
              </List>
            </>
          )}

          {account && <p className="u-help">The installed program is not counted.</p>}
        </>
      )}

      <ClearDialog title={clear?.title ?? ''} request={clear?.req ?? null} onClose={() => setClear(null)} onDone={() => { void refetch() }} />
    </div>
  )
}
