import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle, Archive, BarChart2, BookOpen, CheckSquare, ChevronRight, Clock, File, FolderOpen, Loader2, MessageSquare, Pause, Play,
  Plug2, Plus, RefreshCw, ScrollText, Search, Shield, Users, type LucideIcon,
} from 'lucide-react'
import { projectsApi, type Project, type ProjectStatus } from '@/api/projects'
import { mcpApi } from '@/api/mcp'
import { useChatStore } from '@/store/chatStore'
import { cn } from '@/lib/utils'
import { extractErrorDetail } from '@/lib/errors'
import { reportSyncProblem } from '@/hooks/useProjectSync'
import { IconButton, SearchBox, StatusDot } from '@/ui'
import FilterPopover from './FilterPopover'
import { DEFAULT_FILTER, applyFilters, isFilterActive, type FilterState } from './lists'

/** The 11 project sections (same keys, order and add-buttons as before). `add` = the section has a "new" action. */
export const PROJECT_SECTIONS: { key: string; label: string; icon: LucideIcon; add: boolean }[] = [
  { key: 'overview', label: 'Overview', icon: BarChart2, add: false },
  { key: 'conversations', label: 'Conversations', icon: MessageSquare, add: true },
  { key: 'tasks', label: 'Tasks', icon: CheckSquare, add: false },
  { key: 'files', label: 'Files', icon: File, add: true },
  { key: 'knowledge', label: 'Knowledge', icon: BookOpen, add: true },
  { key: 'agents', label: 'Agents', icon: Users, add: true },
  { key: 'daemons', label: 'Daemons', icon: Clock, add: true },
  { key: 'mcp', label: 'MCP', icon: Plug2, add: false },
  { key: 'errors', label: 'Errors', icon: AlertTriangle, add: false },
  { key: 'journal', label: 'Journal', icon: ScrollText, add: false },   // what the project memory wrote after each run
  { key: 'policies', label: 'Policies', icon: Shield, add: false },
]

const STATUS_GROUPS: { status: ProjectStatus; label: string }[] = [
  { status: 'active', label: 'Active' }, { status: 'paused', label: 'Paused' }, { status: 'archived', label: 'Archived' },
]
const statusTone = (s: ProjectStatus) => (s === 'active' ? 'ok' : s === 'paused' ? 'warn' : undefined)

export default function ProjectList({ onNavigate }: { onNavigate?: () => void }) {
  const [search, setSearch] = useState('')
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const [filters, setFilters] = useState<FilterState>(DEFAULT_FILTER)
  const setViewProject = useChatStore(s => s.setViewProject)
  const projectBrowseId = useChatStore(s => s.projectBrowseId)
  const viewMode = useChatStore(s => s.viewMode)
  const qc = useQueryClient()

  const { data: projects = [], isLoading } = useQuery<Project[]>({ queryKey: ['projects'], queryFn: projectsApi.list, staleTime: 60_000 })

  const { mutate: setStatus, isPending: settingStatus, variables: statusVars } = useMutation({
    mutationFn: ({ id, status }: { id: string; status: ProjectStatus }) => projectsApi.update(id, { status }),
    onSuccess: (_d, { id }) => { qc.invalidateQueries({ queryKey: ['projects'] }); qc.invalidateQueries({ queryKey: ['project', id] }) },
  })
  // One shared mutation for every row (a per-row hook would run one poll loop per project).
  const { mutate: syncRow, isPending: syncing, variables: syncVars, error: syncError } = useMutation({ mutationFn: (id: string) => projectsApi.sync(id), onError: (e, id) => { reportSyncProblem(id, e) } })

  // The project that is open is always expanded.
  useEffect(() => { if (projectBrowseId) setExpanded(e => ({ ...e, [projectBrowseId]: true })) }, [projectBrowseId])

  const q = search.trim().toLowerCase()
  let list = q ? projects.filter(p => p.name.toLowerCase().includes(q) || (p.description ?? '').toLowerCase().includes(q)) : [...projects]
  if (filters.status !== 'all') list = list.filter(p => p.status === filters.status)
  list = applyFilters(list, filters, { updated: p => p.updated_at ?? p.created_at, created: p => p.created_at, name: p => p.name })

  const open = (id: string) => { setViewProject(id); onNavigate?.() }
  const syncTitle = (id: string) => (syncVars === id && syncError ? extractErrorDetail(syncError, 'Sync failed') : 'Sync now')

  const row = (p: Project) => {
    const isOpen = !!expanded[p.id]
    const viewing = viewMode === 'projects' && p.id === projectBrowseId
    const busy = settingStatus && statusVars?.id === p.id
    return (
      <div key={p.id}>
        <div className="u-proj-row" aria-current={(viewing && !isOpen) || undefined}>
          <button type="button" className="u-proj-main" aria-expanded={isOpen}
            onClick={() => { setExpanded(e => ({ ...e, [p.id]: !e[p.id] })); open(p.id) }}>
            <ChevronRight size={14} className={cn('u-chev-r', isOpen && 'u-open')} aria-hidden />
            <FolderOpen size={14} aria-hidden />
            <span className="u-pname u-grow u-trunc">{p.name}</span>
            <StatusDot tone={p.status === 'active' ? 'ok' : p.status === 'paused' ? 'warn' : undefined} />
          </button>
          <span className="u-proj-actions">
            {p.status === 'active' && <IconButton label={syncTitle(p.id)} disabled={syncing && syncVars === p.id} onClick={() => syncRow(p.id)}><RefreshCw size={13} className={syncing && syncVars === p.id ? 'u-spin' : ''} /></IconButton>}
            {p.status === 'active' && <IconButton label="Pause project" disabled={busy} onClick={() => setStatus({ id: p.id, status: 'paused' })}><Pause size={13} /></IconButton>}
            {p.status === 'paused' && <IconButton label="Resume project" disabled={busy} onClick={() => setStatus({ id: p.id, status: 'active' })}><Play size={13} /></IconButton>}
            {p.status === 'paused' && <IconButton label="Archive project" disabled={busy} onClick={() => setStatus({ id: p.id, status: 'archived' })}><Archive size={13} /></IconButton>}
          </span>
        </div>
        {isOpen && <SectionTree projectId={p.id} viewing={viewing} onNavigate={onNavigate} />}
      </div>
    )
  }

  return (
    <>
      <div className="u-sb-actions">
        <button type="button" className="u-sb-new" onClick={() => open('__new__')}><Plus size={16} /> New project</button>
        <div className="u-row">
          <SearchBox className="u-grow" icon={<Search size={14} />} placeholder="Search projects" value={search} onChange={e => setSearch(e.target.value)} aria-label="Search projects" />
          <FilterPopover label="Filter projects" filters={filters} onChange={setFilters} active={isFilterActive(filters, true)} withStatus />
        </div>
      </div>
      <div className="u-sb-list">
        {isLoading ? (
          <div style={{ display: 'grid', placeItems: 'center', padding: 32 }}><Loader2 size={16} className="u-spin u-faint" /></div>
        ) : list.length === 0 ? (
          <div className="u-faint" style={{ padding: '24px 12px', fontSize: 'var(--fs-sm)', textAlign: 'center' }}>
            {q ? <>No projects match “{search}”</> : 'No projects yet. Create one to get started.'}
          </div>
        ) : q ? (
          <><div className="u-sb-group">Results · {list.length}</div>{list.map(row)}</>
        ) : (
          STATUS_GROUPS.map(g => {
            const items = list.filter(p => p.status === g.status)
            return items.length ? <div key={g.status}><div className="u-sb-group">{g.label} · {items.length}</div>{items.map(row)}</div> : null
          })
        )}
      </div>
    </>
  )
}

/** The project's sections as a vertical list with live counts (same query keys as the project page, so the cache is shared). */
function SectionTree({ projectId, viewing, onNavigate }: { projectId: string; viewing: boolean; onNavigate?: () => void }) {
  const setViewProject = useChatStore(s => s.setViewProject)
  const setProjectBrowseTab = useChatStore(s => s.setProjectBrowseTab)
  const projectBrowseTab = useChatStore(s => s.projectBrowseTab)
  const setViewAgents = useChatStore(s => s.setViewAgents)
  const setViewAgentDetail = useChatStore(s => s.setViewAgentDetail)
  const setViewDaemons = useChatStore(s => s.setViewDaemons)
  const setViewDaemonDetail = useChatStore(s => s.setViewDaemonDetail)
  const setProjectConvId = useChatStore(s => s.setProjectConvId)
  const setProjectKnowledgeUpload = useChatStore(s => s.setProjectKnowledgeUpload)

  const { data: convs } = useQuery({ queryKey: ['project-conversations', projectId], queryFn: () => projectsApi.listConversations(projectId), staleTime: 30_000 })
  const { data: agents } = useQuery({ queryKey: ['project-agents', projectId], queryFn: () => projectsApi.listAgents(projectId), staleTime: 30_000 })
  const { data: daemons } = useQuery({ queryKey: ['project-daemons', projectId], queryFn: () => projectsApi.listDaemons(projectId), staleTime: 30_000 })
  const { data: mcps } = useQuery({ queryKey: ['project-mcp', projectId], queryFn: () => mcpApi.list(projectId), staleTime: 30_000 })
  const { data: files } = useQuery({ queryKey: ['project-files', projectId], queryFn: () => projectsApi.listFiles(projectId), staleTime: 30_000 })

  const counts: Record<string, number | null> = {
    conversations: convs?.length ?? null,
    files: files ? files.files.filter(f => f.purpose === 'workspace').length : null,
    knowledge: files ? files.files.filter(f => f.purpose === 'knowledge').length : null,
    agents: agents?.length ?? null,
    daemons: daemons?.length ?? null,
    mcp: mcps?.length ?? null,
  }

  const go = (key: string) => { setViewProject(projectId); setProjectBrowseTab(key); onNavigate?.() }
  const add = (key: string) => {
    switch (key) {
      case 'agents': setViewAgents(); setViewAgentDetail('__new__'); break
      case 'daemons': setViewDaemons(); setViewDaemonDetail('__new__'); break
      case 'conversations': setViewProject(projectId); setProjectBrowseTab('conversations'); setProjectConvId('__new__', 'New conversation'); break
      case 'files': setViewProject(projectId); setProjectBrowseTab('files'); break
      case 'knowledge': setViewProject(projectId); setProjectBrowseTab('knowledge'); setProjectKnowledgeUpload(true); break
    }
    onNavigate?.()
  }

  return (
    <div className="u-psec-tree">
      {PROJECT_SECTIONS.map(s => {
        const current = viewing && projectBrowseTab === s.key
        const count = counts[s.key]
        return (
          <div key={s.key} className="u-psec-row">
            <button type="button" className="u-psec-item" aria-current={current || undefined} onClick={() => go(s.key)}>
              <s.icon size={14} aria-hidden />
              <span className="u-grow">{s.label}</span>
              {count != null && count > 0 && <span className="u-count">{count}</span>}
            </button>
            {s.add && <IconButton label={`New ${s.label.replace(/s$/, '').toLowerCase()}`} className="u-psec-add" onClick={() => add(s.key)}><Plus size={13} /></IconButton>}
          </div>
        )
      })}
    </div>
  )
}

export { statusTone }
