import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronDown, ChevronRight, Loader2, RefreshCw, Search } from 'lucide-react'
import { toolsApi } from '@/api/tools'
import { useSessionStore } from '@/store/sessionStore'
import type { Tool } from '@/types/api'

// ─── Authority options ───────────────────────────────────────────────────────
const AUTHORITY_OPTIONS = [
  { value: 'read_only',   label: 'Read Only',   color: 'var(--ok)', dim: 'color-mix(in srgb, var(--ok) 10%, transparent)',  border: 'color-mix(in srgb, var(--ok) 30%, transparent)'  },
  { value: 'mutating',    label: 'Mutating',    color: 'var(--warn)',   dim: 'color-mix(in srgb, var(--warn) 10%, transparent)', border: 'color-mix(in srgb, var(--warn) 30%, transparent)' },
  { value: 'destructive', label: 'Destructive', color: 'var(--bad)',  dim: 'color-mix(in srgb, var(--bad) 10%, transparent)', border: 'color-mix(in srgb, var(--bad) 30%, transparent)' },
] as const

// ─── Tools manager (Capabilities › Tools) ────────────────────────────────────
// The tool browser that used to sit at the bottom of the long session-settings page. Same groups (Default, Custom, MCP), same per-tool switches.
export default function ToolsPanel() {
  const config    = useSessionStore(s => s.config)
  const setConfig = useSessionStore(s => s.setConfig)
  const { data: tools = [], isLoading: toolsLoading } = useQuery({ queryKey: ['tools'], queryFn: toolsApi.listAll })
  const defaultTools = tools.filter((t: Tool) => t.source === 'default')
  const mcpTools     = tools.filter((t: Tool) => t.source === 'mcp')
  const customTools  = tools.filter((t: Tool) => t.source === 'custom')
  const handleToolToggle = (name: string) => {
    const current = config.tools_enabled ?? []
    setConfig({ tools_enabled: current.includes(name) ? current.filter(n => n !== name) : [...current, name] })
  }
  return (
    <div className="flex flex-col flex-1 h-full overflow-hidden" style={{ background: 'var(--bg)' }}>
      <div className="detail-header">
        <div style={{ flex: 1, minWidth: 0 }}>
          <h2 className="dh-title">Tools</h2>
          <p className="dh-sub">What EVA can use: built-in, custom and MCP tools</p>
        </div>
      </div>
      <div className="flex-1 overflow-y-auto p-4">
        <ToolsContent toolsLoading={toolsLoading} defaultTools={defaultTools} mcpTools={mcpTools} customTools={customTools} config={config} onToolToggle={handleToolToggle} />
      </div>
    </div>
  )
}

function parseAuthorities(v?: string | string[]): string[] {
  if (!v) return AUTHORITY_OPTIONS.map(a => a.value)
  if (Array.isArray(v)) return v
  const parts = v.split(',').map(s => s.trim()).filter(Boolean)
  return parts.length > 0 ? parts : AUTHORITY_OPTIONS.map(a => a.value)
}

// ─── ToolsContent — tool browser only ────────────────────────────────────────
function ToolsContent({
  toolsLoading, defaultTools, mcpTools, customTools, config, onToolToggle,
}: {
  toolsLoading:  boolean
  defaultTools:  Tool[]
  mcpTools:      Tool[]
  customTools:   Tool[]
  config:        ReturnType<typeof useSessionStore.getState>['config']
  onToolToggle:  (name: string) => void
}) {
  const [search, setSearch] = useState('')

  const filter = (list: Tool[]) =>
    !search.trim() ? list : list.filter(t =>
      t.name.toLowerCase().includes(search.toLowerCase()) ||
      (t.description ?? '').toLowerCase().includes(search.toLowerCase())
    )

  const filteredDefault = filter(defaultTools)
  const filteredCustom  = filter(customTools)
  const filteredMcp     = filter(mcpTools)
  const searchActive    = search.trim().length > 0
  const noneFound       = searchActive &&
    filteredDefault.length + filteredCustom.length + filteredMcp.length === 0

  return (
    <div className="flex flex-col gap-4">

      {/* Search */}
      <div className="flex items-center gap-2 px-3 py-2 rounded-lg"
        style={{ background: 'var(--surface-2)', border: '1px solid var(--border)' }}>
        <Search size={11} style={{ color: 'var(--text-3)', flexShrink: 0 }} />
        <input
          type="text"
          placeholder="Search tools…"
          value={search}
          onChange={e => setSearch(e.target.value)}
          className="flex-1 text-xs outline-none bg-transparent"
          style={{ color: 'var(--text)' }}
        />
      </div>

      {/* Browser groups — loading / empty / populated */}
      {toolsLoading ? (
        <div className="flex items-center gap-2 text-xs py-2" style={{ color: 'var(--text-3)' }}>
          <Loader2 size={11} className="u-spin" /> Loading tools…
        </div>
      ) : noneFound ? (
        <p className="text-xs text-center py-2" style={{ color: 'var(--text-3)' }}>
          No tools match "{search}"
        </p>
      ) : (
        <>
          <ToolBrowserGroup label="Default" tools={filteredDefault} badgeColor="var(--accent)"
            isDefault enabledNames={config.tools_enabled ?? []} onToggle={onToolToggle}
            allowedAuthorities={parseAuthorities(config.allowed_authorities)} />
          <ToolBrowserGroup label="Custom"  tools={filteredCustom}  badgeColor="var(--warn)"
            enabledNames={config.tools_enabled ?? []} onToggle={onToolToggle}
            allowedAuthorities={parseAuthorities(config.allowed_authorities)} />
          <ToolBrowserGroup label="MCP"     tools={filteredMcp}     badgeColor="var(--neural)"
            enabledNames={config.tools_enabled ?? []} onToggle={onToolToggle}
            allowedAuthorities={parseAuthorities(config.allowed_authorities)} />
        </>
      )}

    </div>
  )
}

// ─── ToolBrowserGroup — collapsible group, click-to-show description + toggle ─
function ToolBrowserGroup({
  label, tools, badgeColor, isDefault = false, enabledNames = [], onToggle, allowedAuthorities = [],
}: {
  label:               string
  tools:               Tool[]
  badgeColor:          string
  isDefault?:          boolean
  enabledNames?:       string[]
  onToggle?:           (name: string) => void
  allowedAuthorities?: string[]
}) {
  const [open, setOpen]         = useState(true)
  const [expanded, setExpanded] = useState<string | null>(null)

  // Normalise authority strings for comparison (backend uses "read-only", config uses "read_only")
  const norm = (s: string) => s.replace(/-/g, '_').toLowerCase()
  const normAllowed = allowedAuthorities.map(norm)

  // A tool is authority-blocked when its authority is known but NOT in the allowed set
  const isAuthBlocked = (t: Tool) =>
    !!t.authority && normAllowed.length > 0 && !normAllowed.includes(norm(t.authority))

  // Scroller kicks in once the group exceeds 5 tools
  const SCROLL_THRESHOLD = 5
  const needsScroll = tools.length > SCROLL_THRESHOLD

  return (
    <div>
      <button onClick={() => setOpen(o => !o)} className="flex items-center gap-1.5 w-full mb-1.5 px-0.5">
        {open
          ? <ChevronDown  size={10} style={{ color: badgeColor }} />
          : <ChevronRight size={10} style={{ color: badgeColor }} />}
        <span className="text-xs font-semibold uppercase tracking-widest" style={{ color: 'var(--text-2)' }}>
          {label}
        </span>
        <span className="text-xs px-1.5 py-0.5 rounded-full"
          style={{ background: `${badgeColor}18`, color: badgeColor, border: `1px solid ${badgeColor}30`, fontSize: 'var(--fs-xs)' }}>
          {tools.length}
        </span>
      </button>

      {open && (
        /* Scroll wrapper — plain block div so maxHeight isn't fought by flex layout */
        <div style={needsScroll ? { maxHeight: 200, overflowY: 'auto', overflowX: 'hidden' } : undefined}>
          <div className="flex flex-col gap-1 pl-2">
          {tools.length === 0 && (
            <p className="text-xs py-2 px-1" style={{ color: 'var(--text-3)' }}>
              No {label} tools exist in the system
            </p>
          )}
          {tools.map(t => {
            const showDesc  = expanded === t.name
            const blocked   = isAuthBlocked(t)
            // A tool is effectively enabled only if: not authority-blocked AND (default OR in enabledNames)
            const isEnabled = !blocked && (isDefault || enabledNames.includes(t.name))

            return (
              <div key={t.name} className="rounded-lg overflow-hidden"
                style={{
                  background: 'var(--surface-2)',
                  border: `1px solid ${blocked ? 'color-mix(in srgb, var(--bad) 20%, transparent)' : 'var(--border)'}`,
                  opacity: blocked ? 0.6 : 1,
                }}>

                {/* Tool row */}
                <div className="flex items-center gap-2 px-2.5 py-2"
                  style={{ background: showDesc ? 'var(--accent-bg)' : 'transparent' }}>

                  {/* Name — click expands description */}
                  <button
                    onClick={() => setExpanded(d => d === t.name ? null : t.name)}
                    className="flex items-center gap-2 flex-1 min-w-0 text-left"
                  >
                    <span className="text-xs font-mono font-medium flex-1 truncate"
                      style={{ color: showDesc ? 'var(--accent)' : blocked ? 'var(--text-3)' : 'var(--text)' }}>
                      {t.name}
                    </span>
                    {t.authority && <AuthorityBadge authority={t.authority} />}
                    {/* Section 59: memory_recall Active Recall Mode indicator */}
                    {t.name === 'memory_recall' && isEnabled && (
                      <span
                        className="flex items-center gap-1 px-1.5 py-0.5 rounded-full shrink-0"
                        title="Active Recall Mode — EVA retrieves stored facts on demand rather than pre-loading them into context."
                        style={{
                          fontSize: 'var(--fs-xs)', fontWeight: 600,
                          background: 'color-mix(in srgb, var(--neural) 12%, transparent)',
                          border: '1px solid color-mix(in srgb, var(--neural) 30%, transparent)',
                          color: 'var(--neural)',
                        }}
                      >
                        <RefreshCw size={8} />
                        Active recall
                      </span>
                    )}
                    <ChevronDown size={9} style={{
                      color: 'var(--text-3)',
                      transform: showDesc ? 'rotate(180deg)' : 'none',
                      transition: 'transform 0.15s',
                      flexShrink: 0,
                    }} />
                  </button>

                  {/* Status pill */}
                  {blocked ? (
                    // Authority-blocked — shown for ALL tool types including default
                    <span className="shrink-0 text-xs px-2 py-0.5 rounded-full"
                      style={{
                        fontSize: 'var(--fs-xs)', fontWeight: 600,
                        background: 'color-mix(in srgb, var(--bad) 10%, transparent)',
                        color: 'var(--bad)',
                        border: '1px solid color-mix(in srgb, var(--bad) 25%, transparent)',
                      }}>
                      Auth Blocked
                    </span>
                  ) : isDefault ? (
                    // Default, not blocked — always on
                    <span className="shrink-0 text-xs px-2 py-0.5 rounded-full"
                      style={{
                        fontSize: 'var(--fs-xs)', fontWeight: 600,
                        background: 'color-mix(in srgb, var(--ok) 10%, transparent)',
                        color: 'var(--ok)',
                        border: '1px solid color-mix(in srgb, var(--ok) 25%, transparent)',
                      }}>
                      Always On
                    </span>
                  ) : (
                    // Custom / MCP — toggleable
                    <button
                      onClick={e => { e.stopPropagation(); onToggle?.(t.name) }}
                      className="shrink-0 text-xs px-2 py-0.5 rounded-full transition-all duration-150"
                      style={{
                        fontSize: 'var(--fs-xs)', fontWeight: 600,
                        background: isEnabled ? 'color-mix(in srgb, var(--accent) 12%, transparent)' : 'color-mix(in srgb, var(--bad) 10%, transparent)',
                        color:      isEnabled ? 'var(--accent)'   : 'var(--bad)',
                        border:     `1px solid ${isEnabled ? 'color-mix(in srgb, var(--accent) 30%, transparent)' : 'color-mix(in srgb, var(--bad) 25%, transparent)'}`,
                      }}>
                      {isEnabled ? 'Allowed' : 'Disabled'}
                    </button>
                  )}
                </div>

                {/* Expandable description */}
                {showDesc && (
                  <div className="px-3 pb-2.5" style={{ borderTop: '1px solid var(--border)' }}>
                    <p className="text-xs leading-relaxed pt-2" style={{ color: 'var(--text-2)' }}>
                      {t.description || 'No description available.'}
                    </p>
                    {/* Section 59: memory_recall active recall mode info */}
                    {t.name === 'memory_recall' && isEnabled && (
                      <div
                        className="mt-2 px-2.5 py-2 rounded-lg flex items-start gap-2"
                        style={{ background: 'color-mix(in srgb, var(--neural) 8%, transparent)', border: '1px solid color-mix(in srgb, var(--neural) 20%, transparent)' }}
                      >
                        <RefreshCw size={10} style={{ color: 'var(--neural)', marginTop: 1, flexShrink: 0 }} />
                        <p className="text-xs leading-relaxed" style={{ color: 'var(--neural)' }}>
                          <strong>Active Recall Mode</strong> — Facts retrieved on demand rather than pre-loaded.
                          EVA will call this tool when memory is relevant, instead of automatically injecting
                          your stored facts into the system prompt.
                        </p>
                      </div>
                    )}
                    {blocked && (
                      <p className="text-xs mt-1.5 px-2 py-1 rounded-md"
                        style={{ background: 'color-mix(in srgb, var(--bad) 8%, transparent)', color: 'var(--bad)', border: '1px solid color-mix(in srgb, var(--bad) 20%, transparent)' }}>
                        Blocked — authority level "{t.authority}" is not in the allowed set.
                      </p>
                    )}
                    {t.source && (
                      <p className="text-xs mt-1 font-mono" style={{ color: 'var(--text-3)' }}>
                        source: {t.source}
                      </p>
                    )}
                  </div>
                )}
              </div>
            )
          })}
          </div>
        </div>
      )}
    </div>
  )
}


function AuthorityBadge({ authority }: { authority: string }) {
  const styles: Record<string, { bg: string; color: string; border: string }> = {
    read_only:   { bg: 'color-mix(in srgb, var(--ok) 8%, transparent)',  color: 'var(--ok)', border: 'color-mix(in srgb, var(--ok) 25%, transparent)'  },
    mutating:    { bg: 'color-mix(in srgb, var(--warn) 8%, transparent)', color: 'var(--warn)',   border: 'color-mix(in srgb, var(--warn) 25%, transparent)' },
    destructive: { bg: 'color-mix(in srgb, var(--bad) 8%, transparent)', color: 'var(--bad)',  border: 'color-mix(in srgb, var(--bad) 25%, transparent)' },
  }
  const s = styles[authority] ?? { bg: 'var(--surface-3)', color: 'var(--text-3)', border: 'var(--border)' }
  return (
    <span className="text-xs px-1.5 py-0.5 rounded-full shrink-0"
      style={{ background: s.bg, color: s.color, border: `1px solid ${s.border}`, fontSize: 'var(--fs-xs)' }}>
      {authority.replace(/_/g, ' ')}
    </span>
  )
}
