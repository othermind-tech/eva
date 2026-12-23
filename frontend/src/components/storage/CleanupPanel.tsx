import { useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, ChevronDown, ChevronRight, Database, Eye, FileX, Folder, Loader2, MessageSquare, Search, ShieldCheck, Sparkles, Trash2 } from 'lucide-react'
import { storageApi } from '@/api/storage'
import { formatBytes } from '@/lib/utils'
import type { CleanupAction, CleanupResultItem, CleanupRow, CleanupRun, CleanupScan, CleanupSelection, CleanupSafety } from '@/types/api'
import { Badge, Button, Dialog, EmptyState } from '@/ui'
import { actionText, ageText, CATEGORY_TITLES, errText, SAFETY, sizeText } from './format'

// P-21 — the cleaner. Scan (changes nothing) → review rows grouped by category (a safe orphan row is ticked, everything else is not) → confirm
// (two groups: to the trash, and deleted immediately) → results (each item: moved, deleted, skipped or failed, with the server's reason in words).
// The backend scans again when it runs and works the selection out itself, so a row that changed since the scan is handled there.
// Never show internal names: titles and details come written for a person. The Electron cache rows belong to the shell and are not here yet.

const SAFETY_ICON: Record<CleanupSafety, typeof ShieldCheck> = { safe: ShieldCheck, check_first: AlertTriangle, review: Eye }

function CategoryIcon({ kind }: { kind: string }) {
  const I = kind.includes('conversation') ? MessageSquare : kind === 'database_space' ? Database : kind.includes('missing') ? FileX : Folder
  return <I size={16} aria-hidden />
}

function ActionMarker({ row }: { row: CleanupRow }) {
  const tone: Record<CleanupAction, 'ok' | 'bad' | 'warn' | 'accent'> = { trash: 'ok', delete: 'bad', mixed: 'warn', compact: 'accent' }
  const label: Record<CleanupAction, string> = { trash: 'To the trash', delete: 'Deleted immediately', mixed: 'Trash and delete', compact: 'Compacts' }
  return <Badge tone={tone[row.action]} title={actionText(row)}>{row.action === 'delete' && <Trash2 size={11} aria-hidden />} {label[row.action]}</Badge>
}

export default function CleanupPanel() {
  const qc = useQueryClient()
  const [scan, setScan] = useState<CleanupScan | null>(null)
  const [scanning, setScanning] = useState(false)
  const [scanError, setScanError] = useState<string | null>(null)
  const [whole, setWhole] = useState<Set<string>>(new Set())            // rows ticked as a whole
  const [pick, setPick] = useState<Record<string, Set<string>>>({})     // rows with only some items ticked
  const [open, setOpen] = useState<string | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [running, setRunning] = useState(false)
  const [runError, setRunError] = useState<string | null>(null)
  const [done, setDone] = useState<CleanupRun | null>(null)

  const doScan = async () => {
    setScanning(true); setScanError(null); setDone(null)
    try {
      const s = await storageApi.scan()
      setScan(s); setPick({}); setOpen(null)
      setWhole(new Set(s.rows.filter(r => r.selected_by_default).map(r => r.id)))
    } catch (e) { setScanError(errText(e, 'Could not scan.')) } finally { setScanning(false) }
  }

  const selections = useMemo<CleanupSelection[]>(() => {
    const out: CleanupSelection[] = []
    for (const r of scan?.rows ?? []) {
      const items = pick[r.id]
      if (items && items.size > 0) out.push({ id: r.id, item_ids: [...items] })
      else if (whole.has(r.id)) out.push({ id: r.id })
    }
    return out
  }, [scan, whole, pick])

  // What the confirmation says goes where: a whole row uses the row's own split; ticked items follow the row's action.
  const plan = useMemo(() => {
    let trash = 0, del = 0, compact = false, mixedItems = false, chats = false
    for (const s of selections) {
      const r = scan?.rows.find(x => x.id === s.id); if (!r) continue
      if (r.action === 'compact') { compact = true; continue }
      if (r.category === 'conversations') chats = true
      if (!s.item_ids) { trash += r.trash_bytes; del += r.delete_bytes; continue }
      const bytes = r.items.filter(i => s.item_ids!.includes(i.id)).reduce((n, i) => n + i.bytes, 0)
      if (r.action === 'trash') trash += bytes
      else if (r.action === 'delete') del += bytes
      else mixedItems = true
    }
    return { trash, del, compact, mixedItems, chats }
  }, [selections, scan])

  const toggleRow = (r: CleanupRow, on: boolean) => {
    setWhole(w => { const n = new Set(w); if (on) n.add(r.id); else n.delete(r.id); return n })
    setPick(p => { const n = { ...p }; delete n[r.id]; return n })
  }
  const toggleItem = (r: CleanupRow, itemId: string) => {
    setPick(p => {
      const cur = new Set(p[r.id] ?? [])
      if (cur.has(itemId)) cur.delete(itemId); else cur.add(itemId)
      return { ...p, [r.id]: cur }
    })
  }
  const rowState = (r: CleanupRow): 'all' | 'some' | 'none' => (pick[r.id]?.size ? 'some' : whole.has(r.id) ? 'all' : 'none')

  const run = async () => {
    setRunning(true); setRunError(null)
    try {
      const res = await storageApi.run(selections)
      setDone(res); setConfirming(false)
      void qc.invalidateQueries({ queryKey: ['cleanup-trash'] }); void qc.invalidateQueries({ queryKey: ['storage-account'] })
    } catch (e) {
      const st = (e as { status?: number }).status
      setRunError(st === 409 ? 'A cleanup is already running. Wait for it to finish, then try again.' : errText(e, 'Could not clean up.'))
    } finally { setRunning(false) }
  }

  const grouped = useMemo(() => {
    const m = new Map<string, CleanupRow[]>()
    for (const r of scan?.rows ?? []) m.set(r.category, [...(m.get(r.category) ?? []), r])
    return [...m.entries()]
  }, [scan])

  // ── results ──
  if (done) {
    const by = (o: CleanupResultItem['outcome']) => done.results.filter(r => r.outcome === o)
    const t = done.totals
    return (
      <div className="u-clean">
        <h2 className="u-stor-h">Cleanup finished</h2>
        <p className="u-lead">
          {t.trashed_items > 0 && <>{t.trashed_items} moved to the trash ({formatBytes(t.trashed_bytes)}). </>}
          {t.deleted_items > 0 && <>{t.deleted_items} deleted ({formatBytes(t.deleted_bytes)}). </>}
          {t.compacted_bytes > 0 && <>{formatBytes(t.compacted_bytes)} given back by the database. </>}
          {t.skipped > 0 && <>{t.skipped} skipped. </>}{t.failed > 0 && <>{t.failed} failed.</>}
        </p>
        {(['skipped', 'failed'] as const).map(o => by(o).length > 0 && (
          <div key={o} className={`u-inline-note ${o === 'failed' ? 'u-bad' : 'u-warn'} u-clean-note`}>
            <b>{o === 'failed' ? 'Failed' : 'Skipped'}</b>
            <ul>{by(o).map((r, i) => <li key={i}>{r.title}: {r.message || r.reason}</li>)}</ul>
          </div>
        ))}
        {done.results.filter(r => r.outcome === 'deleted' && r.reason === 'trash_full').length > 0 && (
          <div className="u-inline-note u-warn" role="note">The trash was full, so some items were deleted instead of moved: {done.results.filter(r => r.reason === 'trash_full').map(r => r.title).join(', ')}.</div>
        )}
        {done.truncated && <p className="u-help">The scan ran out of budget, so a second scan may find more.</p>}
        <div className="u-row"><Button variant="primary" onClick={() => { void doScan() }}><Search size={14} /> Scan again</Button></div>
      </div>
    )
  }

  return (
    <div className="u-clean">
      <div className="u-stor-bar-head">
        <span className="u-help">A scan only looks. Nothing is removed until you choose what to clean and confirm.</span>
        <span className="u-grow" />
        <Button variant={scan ? undefined : 'primary'} onClick={() => { void doScan() }} disabled={scanning}>{scanning ? <Loader2 size={14} className="u-spin" /> : <Search size={14} />} {scan ? 'Scan again' : 'Scan'}</Button>
      </div>

      {scanning && <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> Looking for things to clean up. This can take several seconds.</p>}
      {scanError && <div className="u-inline-note u-bad" role="alert">{scanError}</div>}

      {scan && !scanning && scan.rows.length === 0 && <EmptyState icon={<Sparkles aria-hidden />} title="Nothing to clean up">EVA found no leftovers, unused chats or extra files.</EmptyState>}

      {scan && !scanning && scan.rows.length > 0 && (
        <>
          {scan.truncated && <div className="u-inline-note u-warn" role="note">The scan ran out of budget on a very large install, so these numbers are a lower bound.</div>}
          {grouped.map(([cat, rows]) => (
            <section key={cat} className="u-clean-group">
              <h2 className="u-stor-h">{CATEGORY_TITLES[cat] ?? cat}</h2>
              <div className="u-list">
                {rows.map(r => {
                  const st = rowState(r); const isOpen = open === r.id; const S = SAFETY[r.safety]; const SI = SAFETY_ICON[r.safety]
                  return (
                    <div key={r.id} className="u-script-item">
                      <div className="u-list-row u-clean-row">
                        <input type="checkbox" aria-label={`Select ${r.title}`} checked={st === 'all'} ref={el => { if (el) el.indeterminate = st === 'some' }} onChange={e => toggleRow(r, e.target.checked)} />
                        <span className="u-i" aria-hidden><CategoryIcon kind={r.kind} /></span>
                        <button type="button" className="u-script-head u-grow" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : r.id)} disabled={r.items.length === 0}>
                          <span className="u-grow">
                            <span className="u-t u-block">{r.title}</span>
                            <span className="u-d u-block">{r.detail}</span>
                            <span className="u-d u-block">{actionText(r)}{r.last_modified ? ` · last changed ${ageText(r.last_modified)}` : ''}</span>
                          </span>
                          {r.items.length > 0 && <span className="u-i" aria-hidden>{isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</span>}
                        </button>
                        <span className="u-clean-badges">
                          <Badge tone={S.tone} title={S.hint}><SI size={11} aria-hidden /> {S.label}</Badge>
                          <ActionMarker row={r} />
                        </span>
                        <b className="u-stor-size">{sizeText(r.bytes, r.truncated)}</b>
                      </div>
                      {isOpen && (
                        <div className="u-script-body">
                          {r.items.map(it => {
                            const checked = st === 'all' || pick[r.id]?.has(it.id)
                            return (
                              <label key={it.id} className="u-chk u-clean-item">
                                <input type="checkbox" checked={!!checked} onChange={() => { if (st === 'all') { toggleRow(r, false); setPick(p => ({ ...p, [r.id]: new Set(r.items.filter(x => x.id !== it.id).map(x => x.id)) })) } else toggleItem(r, it.id) }} />
                                <span className="u-grow"><span className="u-t u-block u-lib-name">{it.title}</span>{it.detail && <span className="u-d u-block">{it.detail}</span>}</span>
                                <span className="u-d">{formatBytes(it.bytes)}</span>
                              </label>
                            )
                          })}
                          {r.items_truncated && <p className="u-help">Only the biggest {r.items.length} are listed. Ticking the row takes all {r.item_count}.</p>}
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            </section>
          ))}
          <div className="u-clean-foot">
            <span className="u-help">{selections.length === 0 ? 'Nothing selected.' : `${selections.length} ${selections.length === 1 ? 'row' : 'rows'} selected.`}</span>
            <span className="u-grow" />
            <Button variant="danger" disabled={selections.length === 0} onClick={() => { setRunError(null); setConfirming(true) }}><Trash2 size={14} /> Clean selected…</Button>
          </div>
        </>
      )}

      <Dialog open={confirming} onOpenChange={o => { if (!o && !running) setConfirming(false) }} tone="bad" icon={<Trash2 size={14} />} width={480}
        title="Clean up the selected items?" description="Please read what happens to each group"
        footer={<>
          <Button onClick={() => setConfirming(false)} disabled={running}>Cancel</Button>
          <span className="u-grow" />
          <Button variant="danger" loading={running} onClick={() => { void run() }}>Clean up</Button>
        </>}>
        {plan.trash > 0 && <div className="u-inline-note u-clean-note"><div><b>Moved to the trash: {formatBytes(plan.trash)}</b><div className="u-help">You can put it back for 7 days.{plan.chats && ' A chat comes back without its links to library files, its saved plans and the detail of its runs.'}</div></div></div>}
        {plan.del > 0 && <div className="u-inline-note u-bad u-clean-note"><div><b>Deleted immediately: {formatBytes(plan.del)}</b><div className="u-help">This cannot be undone.</div></div></div>}
        {plan.mixedItems && <div className="u-inline-note u-warn" role="note">Some chosen items may be too big for the trash and are deleted at once instead; the results will say which.</div>}
        {plan.compact && <div className="u-inline-note u-clean-note"><div><b>The database gives back its empty space</b><div className="u-help">Nothing is deleted. It needs EVA to be idle and a little free disk space.</div></div></div>}
        <ul className="u-clean-list">{selections.map(s => { const r = scan?.rows.find(x => x.id === s.id); return r && <li key={s.id}>{r.title}{s.item_ids ? ` (${s.item_ids.length} of ${r.item_count})` : ''}</li> })}</ul>
        {runError && <div className="u-inline-note u-bad" role="alert">{runError}</div>}
      </Dialog>
    </div>
  )
}
