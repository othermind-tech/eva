import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronDown, ChevronRight, Lock, RotateCcw } from 'lucide-react'
import { defaultsApi } from '@/api/defaults'
import { extractErrorDetail } from '@/lib/errors'
import { Badge, Button } from '@/ui'
import { DEFAULT_NOUN as NOUN } from '@/lib/defaults'
import type { DefaultKind } from '@/types/api'

// ORG-01: EVA's default agents, skills and MCPs are read-only. These are the pieces the three screens share: the "Default" and "Off" marks,
// the read-only notice with its "Make a copy" action, and the list of deleted defaults (with Restore) and of defaults not installed because
// the user has their own item with that name.

/** The query keys of each kind's own list, read again after a restore. */
const LIST_KEYS: Record<DefaultKind, string[][]> = { agent: [['agents']], skill: [['skills']], mcp: [['mcp'], ['mcp-health']] }

export function DefaultMarks({ isDefault, enabled }: { isDefault?: boolean; enabled?: boolean }) {
  return (
    <>
      {isDefault && <Badge tone="accent" title="One of EVA's defaults: read-only. Make a copy to change it.">Default</Badge>}
      {enabled === false && <Badge title="Turned off">Off</Badge>}
    </>
  )
}

/** On a default's page: what can be changed without a copy, and the way to make one (none for an MCP: add your own instead). */
export function ReadOnlyNotice({ kind, onCopy }: { kind: DefaultKind; onCopy?: () => void }) {
  const can = kind === 'agent' ? 'turn it on or off and change its model, provider and step limit' : 'turn it on or off'
  return (
    <div className="u-def-note" role="note">
      <Lock size={13} aria-hidden />
      <p>
        This is one of EVA&rsquo;s default {NOUN[kind]}s. You can {can}.{' '}
        {onCopy
          ? <>To change anything else, <button type="button" className="u-sg-link" onClick={onCopy}>make a copy</button>; the copy is yours.</>
          : <>To change anything else, add your own {NOUN[kind]} under another name.</>}
      </p>
    </div>
  )
}

/** Deleted defaults of one kind, with Restore, and defaults not installed because the user has an item of their own with that name. */
export function DeletedDefaults({ kind }: { kind: DefaultKind }) {
  const qc = useQueryClient()
  const [open, setOpen] = useState(true)
  const [error, setError] = useState<{ name: string; text: string } | null>(null)
  const { data = [] } = useQuery({ queryKey: ['defaults'], queryFn: defaultsApi.list, staleTime: 10_000 })
  const items = data.filter(d => d.kind === kind && (d.state === 'deleted' || d.state === 'clash'))
  const { mutate: restore, isPending, variables } = useMutation({
    mutationFn: (name: string) => defaultsApi.restore(kind, name),
    onSuccess: () => {
      setError(null)
      void qc.invalidateQueries({ queryKey: ['defaults'] })
      for (const key of LIST_KEYS[kind]) void qc.invalidateQueries({ queryKey: key })
    },
    onError: (err, name) => setError({ name, text: extractErrorDetail(err, 'It could not be restored.') }),
  })
  if (items.length === 0) return null
  return (
    <section className="u-def-del" aria-label="Deleted defaults">
      <button type="button" className="u-def-del-head" onClick={() => setOpen(o => !o)} aria-expanded={open}>
        {open ? <ChevronDown size={10} /> : <ChevronRight size={10} />}
        <span>Deleted defaults</span>
        <span className="u-def-count">{items.length}</span>
      </button>
      {open && items.map(d => (
        <div key={d.id} className="u-def-row">
          <div className="u-def-main">
            <span className="u-def-name">{d.name}</span>
            {d.state === 'clash'
              ? <span className="u-def-why">You have your own “{d.name}”, so EVA&rsquo;s is not installed. Rename yours to get it.</span>
              : d.description && <span className="u-def-why">{d.description}</span>}
            {error?.name === d.name && <span className="u-def-err">{error.text}</span>}
          </div>
          {d.state === 'deleted' && (
            <Button size="sm" onClick={() => restore(d.name)} disabled={isPending && variables === d.name}>
              <RotateCcw size={12} /> Restore
            </Button>
          )}
        </div>
      ))}
    </section>
  )
}
