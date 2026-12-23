import { useEffect, useRef, useState } from 'react'
import { ChevronRight, Wand2, Play, MoreHorizontal, Trash2, Loader2, Plus, Search, KeyRound, FilePlus, Check, AlertTriangle, X, Copy } from 'lucide-react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { skillsApi } from '@/api/skills'
import { toolsApi } from '@/api/tools'
import type { SkillInfo, Tool } from '@/types/api'
import { useChatStore } from '@/store/chatStore'
import SkillFileTreeNode from './SkillFileTreeNode'
import { setFrontmatterTools } from './skillHelpers'
import { defaultsApi } from '@/api/defaults'
import { extractErrorDetail } from '@/lib/errors'
import { DefaultMarks, ReadOnlyNotice } from '@/components/defaults/DefaultsBits'
import { deleteDefaultNote } from '@/lib/defaults'
import { Switch } from '@/ui'

// ── Skill folder view (Level 2) ───────────────────────────────────────────────
export default function SkillFolderView({
  name, onBack, onOpenFile,
}: {
  name:       string
  onBack:     () => void
  onOpenFile: (filepath: string) => void
}) {
  const qc = useQueryClient()
  const setViewConversation = useChatStore(s => s.setViewConversation)
  const setViewSkillDetail  = useChatStore(s => s.setViewSkillDetail)
  const [copyMode,      setCopyMode]      = useState(false)
  const [copyName,      setCopyName]      = useState('')
  const [copyError,     setCopyError]     = useState<string | null>(null)
  const [more,          setMore]          = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [showNewFile,   setShowNewFile]   = useState(false)
  const [newFilePath,   setNewFilePath]   = useState('')
  const [toolsOpen,     setToolsOpen]     = useState(false)
  const [toolSearch,    setToolSearch]    = useState('')
  const [savingTools,   setSavingTools]   = useState(false)
  const moreRef  = useRef<HTMLDivElement>(null)
  const toolsRef = useRef<HTMLDivElement>(null)

  // File tree (V5.6 — recursive)
  const { data: filesData, isLoading: listLoading } = useQuery({
    queryKey: ['skills', name, 'files'],
    queryFn:  () => skillsApi.getFiles(name),
    retry:    false,
  })

  // Skill metadata from the list (GET /skills/{name} removed in V5.6); read through the query so on/off shows at once
  const { data: skillList } = useQuery({ queryKey: ['skills'], queryFn: skillsApi.list, staleTime: 30_000 })
  const skill: SkillInfo | undefined = skillList?.find(s => s.name === name)
  // ORG-01: one of EVA's default skills is read-only (its files cannot be written); only on/off, or make a copy
  const isDefault = !!skill?.is_default

  const treeFiles = filesData?.files ?? []

  // Local tools state — initialised from skill cache, editable
  const [localTools, setLocalTools] = useState<string[]>(() => skill?.allowed_tools ?? skill?.tools ?? [])
  useEffect(() => { setLocalTools(skill?.allowed_tools ?? skill?.tools ?? []) }, [skill?.name])

  // All available tools for the add-tool picker
  const { data: allTools = [] } = useQuery<Tool[]>({
    queryKey: ['tools-all'],
    queryFn:  toolsApi.listAll,
    staleTime: 60_000,
  })
  const filteredAvailableTools = (allTools as Tool[]).filter(t =>
    !localTools.includes(t.name) &&
    (!toolSearch || t.name.toLowerCase().includes(toolSearch.toLowerCase()))
  )

  // Write updated tools list back into SKILL.md frontmatter
  const updateSkillTools = async (tools: string[]) => {
    setSavingTools(true)
    try {
      const fileData = await skillsApi.getFile(name, 'SKILL.md')
      const updated  = setFrontmatterTools(fileData.content, tools)
      await skillsApi.writeFile(name, 'SKILL.md', updated)
      qc.invalidateQueries({ queryKey: ['skills'] })
      qc.removeQueries({ queryKey: ['skills', name, 'files', 'SKILL.md'] })
    } catch { /* silently ignore */ }
    finally { setSavingTools(false) }
  }

  const addTool = (toolName: string) => {
    if (localTools.includes(toolName)) return
    const next = [...localTools, toolName]
    setLocalTools(next)
    setToolSearch('')
    setToolsOpen(false)
    updateSkillTools(next)
  }

  const removeTool = (toolName: string) => {
    const next = localTools.filter(t => t !== toolName)
    setLocalTools(next)
    updateSkillTools(next)
  }

  // Close more menu on outside click
  useEffect(() => {
    if (!more) return
    const h = (e: MouseEvent) => {
      if (moreRef.current && !moreRef.current.contains(e.target as Node)) setMore(false)
    }
    document.addEventListener('mousedown', h)
    return () => document.removeEventListener('mousedown', h)
  }, [more])

  // Close tools picker on outside click
  useEffect(() => {
    if (!toolsOpen) return
    const h = (e: MouseEvent) => {
      if (toolsRef.current && !toolsRef.current.contains(e.target as Node)) setToolsOpen(false)
    }
    document.addEventListener('mousedown', h)
    return () => document.removeEventListener('mousedown', h)
  }, [toolsOpen])

  const [deleteError, setDeleteError] = useState<string | null>(null)
  const { mutate: deleteSkill } = useMutation({
    mutationFn: () => skillsApi.delete(name),
    onSuccess:  () => { qc.invalidateQueries({ queryKey: ['skills'] }); qc.invalidateQueries({ queryKey: ['defaults'] }); onBack() },
    onError:    (err: unknown) => setDeleteError(extractErrorDetail(err, 'The skill could not be deleted.')),
  })

  const { mutate: setEnabled, isPending: switching } = useMutation({
    mutationFn: (enabled: boolean) => defaultsApi.setSkillEnabled(name, enabled),
    onSuccess:  () => { qc.invalidateQueries({ queryKey: ['skills'] }); qc.invalidateQueries({ queryKey: ['defaults'] }) },
  })

  const { mutate: copySkill, isPending: copying } = useMutation({
    mutationFn: (newName: string) => skillsApi.copy(name, newName),
    onSuccess:  (copy) => { qc.invalidateQueries({ queryKey: ['skills'] }); setCopyMode(false); setCopyName(''); setViewSkillDetail(copy.name) },
    onError:    (err: unknown) => setCopyError(extractErrorDetail(err, 'The copy could not be made.')),
  })
  const submitCopy = () => {
    const t = copyName.trim()
    if (!t) return
    if (!/^[a-z0-9][a-z0-9_-]*$/.test(t)) { setCopyError('Lowercase letters, numbers, hyphens and underscores only.'); return }
    setCopyError(null)
    copySkill(t)
  }
  const openCopy = () => { setCopyMode(true); setCopyName(''); setCopyError(null) }

  const { mutate: deleteFile } = useMutation({
    mutationFn: (filepath: string) => skillsApi.deleteFile(name, filepath),
    onSuccess:  (_, filepath) => {
      qc.invalidateQueries({ queryKey: ['skills', name, 'files'] })
      qc.removeQueries({ queryKey: ['skills', name, 'files', filepath] })
    },
  })

  const { mutate: createFile, isPending: creating } = useMutation({
    mutationFn: (path: string) => skillsApi.writeFile(name, path, ''),
    onSuccess:  (_, path) => {
      qc.invalidateQueries({ queryKey: ['skills', name, 'files'] })
      setShowNewFile(false)
      setNewFilePath('')
      onOpenFile(path)
    },
  })

  return (
    <div className="detail" style={{ position: 'relative' }}>
      {/* Header */}
      <div className="detail-header">
        <button
          onClick={onBack}
          className="flex items-center gap-1 text-xs shrink-0"
          style={{ color: 'var(--text-3)', background: 'none', border: 'none', cursor: 'pointer', padding: '2px 6px 2px 0', marginRight: 4 }}
          onMouseEnter={e => (e.currentTarget.style.color = 'var(--text)')}
          onMouseLeave={e => (e.currentTarget.style.color = 'var(--text-3)')}
        >
          <ChevronRight size={11} style={{ transform: 'rotate(180deg)' }} /> Skills
        </button>
        <div className="dh-icon" style={{ background: 'color-mix(in srgb, var(--neural) 12%, transparent)', borderColor: 'color-mix(in srgb, var(--neural) 25%, transparent)', color: 'var(--neural)' }}>
          <Wand2 size={20} />
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>
          <h2 className="dh-title" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>{name}<DefaultMarks isDefault={isDefault} enabled={skill?.enabled} /></h2>
          <p className="dh-sub">
            /{name}{skill?.version ? ` · v${skill.version}` : ''}
            {treeFiles.length > 0 ? ` · ${treeFiles.length} item${treeFiles.length !== 1 ? 's' : ''}` : ''}
          </p>
        </div>
        <div className="detail-actions">
          {isDefault && (
            <span className="flex items-center gap-2" style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>
              {skill?.enabled === false ? 'Off' : 'On'}
              <Switch checked={skill?.enabled !== false} onCheckedChange={v => setEnabled(v)} disabled={switching}
                label={skill?.enabled === false ? 'Turn this skill on' : 'Turn this skill off (it is listed but never offered to the model)'} />
            </span>
          )}
          {isDefault && (
            <button className="btn ghost" onClick={openCopy} title="Make a copy of your own, to change it" style={{ color: copyMode ? 'var(--accent)' : undefined }}>
              <Copy size={12} /> Make a copy
            </button>
          )}
          <button className="btn primary" onClick={() => setViewConversation()}>
            <Play size={12} /> Run
          </button>
          <div style={{ position: 'relative' }} ref={moreRef}>
            <button className="icon-btn" style={{ width: 30, height: 30 }} onClick={() => setMore(m => !m)}>
              <MoreHorizontal size={15} />
            </button>
            {more && (
              <div className="popover" style={{ top: 36, right: 0, minWidth: 180 }} onClick={e => e.stopPropagation()}>
                {!isDefault && (
                  <button className="pop-item" onClick={() => { openCopy(); setMore(false) }}>
                    <Copy size={13} /> Make a copy
                  </button>
                )}
                <button className="pop-item danger" onClick={() => { setConfirmDelete(true); setMore(false) }}>
                  <Trash2 size={13} /> Delete skill
                </button>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Make a copy (ORG-01): the copy is the user's own, under a new name */}
      {copyMode && (
        <div style={{ padding: '10px 20px 12px', borderBottom: '1px solid var(--border)', background: 'color-mix(in srgb, var(--accent) 3%, transparent)', flexShrink: 0 }}>
          <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-2)', marginBottom: 8 }}>Make a copy of <strong style={{ fontFamily: 'var(--font-mono)' }}>{name}</strong> as your own skill (a name of your own: not starting with eva-, not one of EVA&rsquo;s defaults):</p>
          <div className="flex items-center gap-2">
            <input
              autoFocus
              className="form-input"
              style={{ width: 260, fontSize: 'var(--fs-sm)', fontFamily: 'var(--font-mono)' }}
              value={copyName}
              onChange={e => { setCopyName(e.target.value.replace(/\s+/g, '-').toLowerCase()); setCopyError(null) }}
              onKeyDown={e => { if (e.key === 'Enter') submitCopy(); if (e.key === 'Escape') setCopyMode(false) }}
              placeholder={`${name}-mine`}
              aria-label="Name of the copy"
            />
            <button className="btn ghost" onClick={submitCopy} disabled={!copyName.trim() || copying}>
              {copying ? <Loader2 size={11} className="u-spin" /> : <Check size={11} />} Make the copy
            </button>
            <button className="btn ghost" onClick={() => setCopyMode(false)}>Cancel</button>
          </div>
          {copyError && <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--bad)', marginTop: 4 }}>{copyError}</p>}
        </div>
      )}

      {/* Body */}
      <div className="detail-body" style={{ maxWidth: 'none' }}>
        {isDefault && <ReadOnlyNotice kind="skill" onCopy={openCopy} />}

        {/* ── NAME ──────────────────────────────────────────────────────────── */}
        <div style={{ marginBottom: 20 }}>
          <div style={{ fontSize: 'var(--fs-xs)', textTransform: 'uppercase', letterSpacing: '0.08em', color: 'var(--text-3)', fontWeight: 600, marginBottom: 8 }}>Name</div>
          <div style={{ padding: '10px 14px', background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 'var(--r-ctl)', fontFamily: 'var(--font-mono)', fontSize: 'var(--fs-sm)', color: 'var(--text)' }}>
            {name}
          </div>
          <p style={{ marginTop: 6, paddingLeft: 2, fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>
            Trigger: <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--neural)', fontWeight: 600 }}>/{name}</span> · type in chat to activate this skill
          </p>
        </div>

        {/* ── DESCRIPTION ───────────────────────────────────────────────────── */}
        {skill?.description && (
          <div style={{ marginBottom: 20 }}>
            <div style={{ fontSize: 'var(--fs-xs)', textTransform: 'uppercase', letterSpacing: '0.08em', color: 'var(--text-3)', fontWeight: 600, marginBottom: 8 }}>Description</div>
            <div style={{ padding: '12px 14px', background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 'var(--r-ctl)', fontSize: 'var(--fs-sm)', color: 'var(--text-2)', lineHeight: 1.65, minHeight: 52 }}>
              {skill.description}
            </div>
          </div>
        )}

        {/* ── VERSION / AUTHOR / LICENSE ────────────────────────────────────── */}
        {(skill?.version || skill?.author || skill?.license) && (
          <div style={{ display: 'flex', gap: 12, marginBottom: 20 }}>
            {skill?.version && (
              <div style={{ flex: '0 0 auto' }}>
                <div style={{ fontSize: 'var(--fs-xs)', textTransform: 'uppercase', letterSpacing: '0.08em', color: 'var(--text-3)', fontWeight: 600, marginBottom: 8 }}>Version</div>
                <div style={{ padding: '8px 14px', background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 'var(--r-ctl)', fontFamily: 'var(--font-mono)', fontSize: 'var(--fs-xs)', color: 'var(--text)', whiteSpace: 'nowrap' }}>
                  v{skill.version}
                </div>
              </div>
            )}
            {skill?.author && (
              <div style={{ flex: 1 }}>
                <div style={{ fontSize: 'var(--fs-xs)', textTransform: 'uppercase', letterSpacing: '0.08em', color: 'var(--text-3)', fontWeight: 600, marginBottom: 8 }}>Author</div>
                <div style={{ padding: '8px 14px', background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 'var(--r-ctl)', fontSize: 'var(--fs-xs)', color: 'var(--text)' }}>
                  {skill.author}
                </div>
              </div>
            )}
            {skill?.license && (
              <div style={{ flex: '0 0 auto' }}>
                <div style={{ fontSize: 'var(--fs-xs)', textTransform: 'uppercase', letterSpacing: '0.08em', color: 'var(--text-3)', fontWeight: 600, marginBottom: 8 }}>License</div>
                <div style={{ padding: '8px 14px', background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 'var(--r-ctl)', fontFamily: 'var(--font-mono)', fontSize: 'var(--fs-xs)', color: 'var(--text-3)', whiteSpace: 'nowrap' }}>
                  {skill.license}
                </div>
              </div>
            )}
          </div>
        )}

        {/* ── BUNDLED TOOLS ─────────────────────────────────────────────────── */}
        <div style={{ marginBottom: 28 }}>
          {/* Header row */}
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 4 }}>
            <div style={{ fontSize: 'var(--fs-md)', fontWeight: 600, color: 'var(--text)' }}>
              Bundled Tools
              {savingTools && <Loader2 size={11} className="u-spin" style={{ marginLeft: 7, color: 'var(--text-3)', display: 'inline' }} />}
            </div>
            {!isDefault && <div style={{ position: 'relative' }} ref={toolsRef}>
              <button
                onClick={() => setToolsOpen(o => !o)}
                className="flex items-center gap-1"
                style={{
                  fontSize: 'var(--fs-xs)', padding: '3px 8px', borderRadius: 6, cursor: 'pointer',
                  color: toolsOpen ? 'var(--accent)' : 'var(--text-3)',
                  background: toolsOpen ? 'color-mix(in srgb, var(--accent) 8%, transparent)' : 'transparent',
                  border: `1px solid ${toolsOpen ? 'color-mix(in srgb, var(--accent) 20%, transparent)' : 'transparent'}`,
                }}
              >
                <Plus size={11} /> Add Tool
              </button>
              {toolsOpen && (
                <div style={{
                  position: 'absolute', right: 0, top: 'calc(100% + 6px)', zIndex: 50,
                  width: 260, background: 'var(--surface-2)', border: '1px solid var(--border)',
                  borderRadius: 'var(--r-ctl)', boxShadow: 'var(--shadow-pop)', overflow: 'hidden',
                }}>
                  <div style={{ padding: '8px 10px', borderBottom: '1px solid var(--border)' }}>
                    <div className="flex items-center gap-2" style={{ background: 'var(--bg)', borderRadius: 6, padding: '5px 9px', border: '1px solid var(--border)' }}>
                      <Search size={11} style={{ color: 'var(--text-3)', flexShrink: 0 }} />
                      <input
                        autoFocus
                        value={toolSearch}
                        onChange={e => setToolSearch(e.target.value)}
                        placeholder="Search tools…"
                        style={{ background: 'transparent', border: 'none', outline: 'none', fontSize: 'var(--fs-xs)', color: 'var(--text)', flex: 1 }}
                      />
                    </div>
                  </div>
                  <div style={{ maxHeight: 200, overflowY: 'auto', padding: '4px 0' }}>
                    {filteredAvailableTools.length === 0 ? (
                      <div style={{ padding: '10px 14px', fontSize: 'var(--fs-xs)', color: 'var(--text-3)' }}>
                        {toolSearch ? 'No tools match.' : 'All available tools already added.'}
                      </div>
                    ) : filteredAvailableTools.map(t => (
                      <button
                        key={t.name}
                        onClick={() => addTool(t.name)}
                        className="w-full text-left"
                        style={{
                          display: 'flex', alignItems: 'center', gap: 8,
                          padding: '7px 14px', fontSize: 'var(--fs-sm)', cursor: 'pointer',
                          color: 'var(--text)', background: 'transparent',
                          border: 'none', transition: 'background 0.1s',
                        }}
                        onMouseEnter={e => (e.currentTarget.style.background = 'color-mix(in srgb, var(--accent) 6%, transparent)')}
                        onMouseLeave={e => (e.currentTarget.style.background = 'transparent')}
                      >
                        <KeyRound size={11} style={{ color: 'var(--accent)', flexShrink: 0 }} />
                        <span style={{ fontFamily: 'var(--font-mono)', flex: 1 }}>{t.name}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>}
          </div>
          <div style={{ fontSize: 'var(--fs-sm)', color: 'var(--text-3)', marginBottom: 14 }}>Tools the skill prefers. Override per-conversation.</div>
          {localTools.length > 0 ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {localTools.map(t => (
                <div
                  key={t}
                  style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '10px 14px', background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 'var(--r-ctl)' }}
                >
                  <KeyRound size={13} style={{ color: 'var(--accent)', flexShrink: 0 }} />
                  <span style={{ fontSize: 'var(--fs-sm)', fontFamily: 'var(--font-mono)', color: 'var(--text)', flex: 1 }}>{t}</span>
                  {!isDefault && <button
                    onClick={() => removeTool(t)}
                    className="icon-btn"
                    title="Remove tool"
                    style={{ width: 22, height: 22, padding: 0, color: 'var(--text-3)', flexShrink: 0 }}
                    onMouseEnter={e => (e.currentTarget.style.color = 'var(--bad)')}
                    onMouseLeave={e => (e.currentTarget.style.color = 'var(--text-3)')}
                  >
                    <X size={12} />
                  </button>}
                </div>
              ))}
            </div>
          ) : (
            <div style={{ padding: '10px 14px', background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 'var(--r-ctl)', fontSize: 'var(--fs-sm)', color: 'var(--text-3)' }}>
              All tools available — no restriction set in this skill.
            </div>
          )}
        </div>

        {/* ── DIVIDER before Files ──────────────────────────────────────────── */}
        <div style={{ borderTop: '1px solid var(--border)', paddingTop: 20 }}>

        {/* Files section header */}
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 14 }}>
          <div style={{ fontSize: 'var(--fs-md)', fontWeight: 600, color: 'var(--text)' }}>Files</div>
          {!isDefault && <button
            onClick={() => setShowNewFile(s => !s)}
            className="flex items-center gap-1"
            style={{
              fontSize: 'var(--fs-xs)', padding: '3px 8px', borderRadius: 6, cursor: 'pointer',
              color: showNewFile ? 'var(--accent)' : 'var(--text-3)',
              background: showNewFile ? 'color-mix(in srgb, var(--accent) 8%, transparent)' : 'transparent',
              border: `1px solid ${showNewFile ? 'color-mix(in srgb, var(--accent) 20%, transparent)' : 'transparent'}`,
            }}
            title="New file"
          >
            <FilePlus size={11} /> New
          </button>}
        </div>

        {/* New file input */}
        {showNewFile && (
          <div className="flex items-center gap-2" style={{ marginBottom: 12 }}>
            <input
              autoFocus
              value={newFilePath}
              onChange={e => setNewFilePath(e.target.value)}
              onKeyDown={e => {
                if (e.key === 'Enter' && newFilePath.trim()) createFile(newFilePath.trim())
                if (e.key === 'Escape') { setShowNewFile(false); setNewFilePath('') }
              }}
              placeholder="phases/06-deploy.md"
              className="form-input mono"
              style={{ flex: 1, fontSize: 'var(--fs-xs)' }}
            />
            <button
              onClick={() => { if (newFilePath.trim()) createFile(newFilePath.trim()) }}
              disabled={!newFilePath.trim() || creating}
              className="icon-btn"
              style={{
                width: 28, height: 28,
                color: newFilePath.trim() ? 'var(--accent)' : 'var(--text-3)',
              }}
            >
              {creating ? <Loader2 size={12} className="u-spin" /> : <Check size={12} />}
            </button>
          </div>
        )}

        {/* File tree */}
        {listLoading ? (
          <div className="flex items-center justify-center gap-2 py-10" style={{ color: 'var(--text-3)' }}>
            <Loader2 size={16} className="u-spin" />
          </div>
        ) : treeFiles.length === 0 ? (
          <p style={{ fontSize: 'var(--fs-sm)', color: 'var(--text-3)', padding: '16px 0' }}>No files found in this skill.</p>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
            {treeFiles.map(entry => (
              <SkillFileTreeNode
                key={entry.path}
                entry={entry}
                onOpenFile={onOpenFile}
                onDeleteFile={isDefault ? undefined : path => deleteFile(path)}
              />
            ))}
          </div>
        )}
        </div>{/* end files wrapper */}
      </div>

      {/* Confirm delete skill overlay */}
      {confirmDelete && (
        <div
          className="flex flex-col items-center justify-center gap-4"
          style={{ position: 'absolute', inset: 0, zIndex: 20, background: 'color-mix(in srgb, var(--bg) 85%, transparent)', backdropFilter: 'blur(6px)', padding: 40, textAlign: 'center' }}
        >
          <AlertTriangle size={28} style={{ color: 'var(--bad)' }} />
          <div>
            <p style={{ fontSize: 'var(--fs-md)', fontWeight: 600, color: 'var(--text)', marginBottom: 6 }}>Delete "{name}"?</p>
            <p style={{ fontSize: 'var(--fs-sm)', color: 'var(--text-3)' }}>{isDefault ? deleteDefaultNote('skill') : 'This removes the entire skill from disk. This cannot be undone.'}</p>
            {deleteError && <p style={{ fontSize: 'var(--fs-xs)', color: 'var(--bad)', marginTop: 6 }}>{deleteError}</p>}
          </div>
          <div className="flex gap-3">
            <button className="btn ghost" onClick={() => setConfirmDelete(false)}>Cancel</button>
            <button className="btn primary" style={{ background: 'var(--bad)', borderColor: 'var(--bad)' }} onClick={() => deleteSkill()}>
              <Trash2 size={12} /> Delete
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
