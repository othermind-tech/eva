import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronDown, ChevronRight, FileCode, Loader2, Trash2 } from 'lucide-react'
import { daemonScriptsApi } from '@/api/daemonScripts'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'
import { serverTime } from '@/lib/serverTime'
import { formatBytes, formatDate } from '@/lib/utils'
import type { DaemonScript } from '@/types/api'
import { Badge, Button, Dialog, EmptyState, IconButton, List, ListRow } from '@/ui'

// P-05a — the saved scripts that script-mode daemons run (Capabilities, Scripts). List, read and delete. Uploading and replacing a script are not built yet
// (settled later); an agent saves a script in a chat with `script_save`, and the user approves it there. A script a daemon uses cannot be deleted (409,
// the daemon names are in the message).

const offline = "Couldn't reach the server. Check your connection and try again."
const text = (e: unknown, fallback: string) => (isUnreachableError(e) ? offline : extractErrorDetail(e, fallback))

function Content({ name }: { name: string }) {
  const { data, isLoading, isError, error } = useQuery({ queryKey: ['daemon-script-content', name], queryFn: () => daemonScriptsApi.content(name), staleTime: 0 })
  if (isLoading) return <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> Loading…</p>
  if (isError) return <p className="u-help u-risk-msg u-bad">{text(error, 'Could not load the script.')}</p>
  return <pre className="u-script-code" tabIndex={0}>{data}</pre>
}

export default function ScriptsView() {
  const qc = useQueryClient()
  const { data, isLoading, isError, error, refetch } = useQuery({ queryKey: ['daemon-scripts'], queryFn: daemonScriptsApi.list, staleTime: 0 })
  const [open, setOpen] = useState<string | null>(null)
  const [target, setTarget] = useState<DaemonScript | null>(null)
  const [working, setWorking] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const scripts = data?.scripts ?? []

  const close = () => { if (!working) { setTarget(null); setMessage(null) } }
  const confirm = async () => {
    if (!target) return
    setWorking(true); setMessage(null)
    try {
      await daemonScriptsApi.remove(target.name)
      void qc.invalidateQueries({ queryKey: ['daemon-scripts'] })
      if (open === target.name) setOpen(null)
      setTarget(null)
    } catch (e) {
      // 409: a daemon uses it; the server's message names the daemons
      setMessage(text(e, 'Could not delete the script.'))
    } finally { setWorking(false) }
  }

  return (
    <div className="u-view">
      <div className="u-page">
        <h1>Scripts</h1>
        <p className="u-help">Saved scripts that daemons can run instead of asking a model. Ask EVA in a chat to write one, for example "report my free disk space every morning": you approve the script before it is saved. A daemon uses one when its mode is "Run a saved script".</p>

        {isLoading && <p className="u-help"><Loader2 size={12} className="u-spin" aria-hidden /> Loading…</p>}
        {isError && <div className="u-inline-note u-bad" role="alert">{text(error, 'Could not load the saved scripts.')} <Button size="sm" onClick={() => { void refetch() }}>Try again</Button></div>}
        {data && scripts.length === 0 && <EmptyState icon={<FileCode aria-hidden />} title="No scripts yet">Scripts that EVA saves for daemons appear here.</EmptyState>}

        {scripts.length > 0 && (
          <List>
            {scripts.map(s => {
              const isOpen = open === s.name
              return (
                <div key={s.name} className="u-script-item">
                  <ListRow>
                    <button type="button" className="u-script-head u-grow" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : s.name)}>
                      <span className="u-i" aria-hidden>{isOpen ? <ChevronDown size={16} /> : <ChevronRight size={16} />}</span>
                      <span className="u-grow">
                        <span className="u-t u-lib-name u-block">{s.name}</span>
                        <span className="u-d u-block">{formatBytes(s.size_bytes)}{s.updated_at ? ` · saved ${formatDate(serverTime(s.updated_at).toISOString())}` : ''}{s.description ? ` · ${s.description}` : ''}</span>
                      </span>
                    </button>
                    {s.used_by.length > 0 ? <Badge>{`Run by ${s.used_by.length} ${s.used_by.length === 1 ? 'daemon' : 'daemons'}`}</Badge> : <Badge tone="warn">Not used</Badge>}
                    <IconButton label={`Delete ${s.name}`} onClick={() => { setMessage(null); setTarget(s) }}><Trash2 size={14} /></IconButton>
                  </ListRow>
                  {isOpen && (
                    <div className="u-script-body">
                      {s.used_by.length > 0 && <p className="u-help">Run by: {s.used_by.join(', ')}</p>}
                      {s.warning && <div className="u-inline-note u-warn" role="note">Warning: {s.warning}</div>}
                      <Content name={s.name} />
                    </div>
                  )}
                </div>
              )
            })}
          </List>
        )}
      </div>

      <Dialog open={target !== null} onOpenChange={o => { if (!o) close() }} tone="bad" icon={<Trash2 size={14} />} width={440}
        title={`Delete "${target?.name ?? ''}"?`} description="This cannot be undone"
        footer={<>
          <Button onClick={close} disabled={working}>Cancel</Button>
          <span className="u-grow" />
          <Button variant="danger" loading={working} disabled={(target?.used_by.length ?? 0) > 0} onClick={() => { void confirm() }}><Trash2 size={14} /> Delete</Button>
        </>}>
        {target && target.used_by.length > 0
          ? <div className="u-inline-note u-warn" role="note">{target.used_by.join(', ')} {target.used_by.length === 1 ? 'runs' : 'run'} this script. Change {target.used_by.length === 1 ? 'that daemon' : 'those daemons'} or delete {target.used_by.length === 1 ? 'it' : 'them'} first.</div>
          : <p className="u-lead">The script is removed. No daemon uses it.</p>}
        {message && <div className="u-inline-note u-bad" role="alert">{message}</div>}
      </Dialog>
    </div>
  )
}
