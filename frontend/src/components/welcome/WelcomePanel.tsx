import { useState, useEffect, useRef } from 'react'
import { X, Globe, Layers, Shield, FolderOpen, BookOpen, ArrowRight, Sparkles } from 'lucide-react'
import { useChatStore } from '@/store/chatStore'
import { BRAND } from '@/lib/brand'
import { useHasChangelog } from '@/hooks/useHasChangelog'
import { useOpenWorkspace } from '@/shell/context'

const FEATURES = [
  {
    icon: Globe,
    color: 'var(--accent)',
    dim: 'color-mix(in srgb, var(--accent) 7%, transparent)',
    border: 'color-mix(in srgb, var(--accent) 18%, transparent)',
    title: 'Provider Agnostic',
    body: 'EVA is not tied to any single AI company. It works with many providers — including Anthropic, OpenAI, Groq, Gemini, Mistral AI, DeepSeek, xAI, Together AI, Ollama, and Ollama Cloud. Switch providers at any time. Your memory, projects, and tools work identically across all of them.',
  },
  {
    icon: Layers,
    color: 'var(--neural)',
    dim: 'color-mix(in srgb, var(--neural) 7%, transparent)',
    border: 'color-mix(in srgb, var(--neural) 18%, transparent)',
    title: 'Multi-Provider Fallback',
    body: 'Configure an ordered chain of backup providers. If your primary hits a rate limit or outage, EVA switches automatically and continues your task without interruption — no failed requests, no manual retry, no lost work.',
  },
  {
    icon: Shield,
    color: 'var(--ok)',
    dim: 'color-mix(in srgb, var(--ok) 7%, transparent)',
    border: 'color-mix(in srgb, var(--ok) 18%, transparent)',
    title: 'Your Machine. Your Data.',
    body: 'Conversations, memory, projects, documents, and agent configurations live in a local workspace on your machine. Nothing is locked in a cloud account you do not control. Run fully offline with Ollama — zero data leaves your device.',
  },
  {
    icon: FolderOpen,
    color: 'var(--warn)',
    dim: 'color-mix(in srgb, var(--warn) 7%, transparent)',
    border: 'color-mix(in srgb, var(--warn) 18%, transparent)',
    title: 'Projects & Project View',
    body: 'Projects are persistent workspaces for ongoing work. EVA maintains a living record of each project — decisions made, tasks tracked, knowledge discovered — and carries it into every conversation. Start a new session already in full context, every time.',
  },
]

export default function WelcomePanel() {
  const setViewConversation = useChatStore(s => s.setViewConversation)
  const setViewDocs         = useChatStore(s => s.setViewDocs)
  const setShowWhatsNew     = useChatStore(s => s.setShowWhatsNew)
  const openWorkspace       = useOpenWorkspace()
  const hasChangelog        = useHasChangelog()   // an edition without release notes has no What's new to open

  const [appVersion, setAppVersion] = useState<string | null>(null)

  useEffect(() => {
    window.electronAPI?.getVersion?.()
      .then((v: string) => setAppVersion(v))
      .catch(() => {})
  }, [])

  // Version pill comet-trace border — measured live rather than hand-calculated
  // (see the comment beside the animated pill JSX for why)
  const wpPillRef = useRef<SVGRectElement>(null)
  const [wpPerimeter, setWpPerimeter] = useState(423)

  useEffect(() => {
    if (wpPillRef.current) setWpPerimeter(wpPillRef.current.getTotalLength())
  }, [appVersion])

  const closeWelcome = () => { setViewConversation(); openWorkspace() }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', width: '100%', height: '100%', background: 'var(--bg)', overflow: 'hidden' }}>

      {/* Sticky top bar — close button */}
      <div style={{
        display: 'flex', alignItems: 'center', justifyContent: 'flex-end',
        padding: '12px 20px',
        borderBottom: '1px solid var(--border)',
        flexShrink: 0,
      }}>
        <button
          onClick={closeWelcome}
          title="Close"
          style={{
            width: 32, height: 32,
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            borderRadius: 'var(--r-ctl)',
            border: '1px solid var(--border)',
            background: 'var(--surface-1)',
            color: 'var(--text-3)',
            cursor: 'pointer',
            transition: 'color 150ms, background 150ms',
          }}
          onMouseEnter={e => { (e.currentTarget as HTMLButtonElement).style.color = 'var(--text)'; (e.currentTarget as HTMLButtonElement).style.background = 'var(--surface-2)' }}
          onMouseLeave={e => { (e.currentTarget as HTMLButtonElement).style.color = 'var(--text-3)';   (e.currentTarget as HTMLButtonElement).style.background = 'var(--surface-1)' }}
        >
          <X size={16} />
        </button>
      </div>

      {/* Scrollable page content */}
      <div style={{ flex: 1, overflowY: 'auto' }}>
      <div style={{ maxWidth: 780, margin: '0 auto', padding: '48px 40px 80px' }}>

        {/* ── Hero ── */}
        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', marginBottom: 56 }}>
          <img
            src="/eva-main.svg"
            alt={BRAND.logoAlt}
            style={{ width: 260, height: 'auto', objectFit: 'contain', display: 'block' }}
          />
          <div style={{ marginTop: 18, display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 8 }}>
            {appVersion ? (
              /* Animated clickable pill — comet traces border once version is known */
              <div
                onClick={hasChangelog ? () => setShowWhatsNew(appVersion) : undefined}
                title={hasChangelog ? 'Version Summary' : undefined}
                style={{
                  position: 'relative',
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  cursor: hasChangelog ? 'pointer' : 'default',
                  width: 200,
                  height: 28,
                }}
              >
                {/* Comet-trace dash values must exactly match this pill's rendered
                    path length or the loop shows a seam/overshoot where it restarts
                    (most visible on the curved end-caps). Browsers don't compute a
                    rounded rect's path length as the plain geometric formula — measure
                    it live via getTotalLength() on the reference rect below instead of
                    hand-calculating, so this can never drift out of sync with the pill's
                    actual size again. wpPerimeter starts at a rough estimate so the
                    animation isn't static for the one frame before the measurement effect runs. */}
                <style>{`
                  @keyframes wp-ch{0%{stroke-dashoffset:0}100%{stroke-dashoffset:-${wpPerimeter}}}
                  @keyframes wp-cb{0%{stroke-dashoffset:3}100%{stroke-dashoffset:-${wpPerimeter - 3}}}
                  @keyframes wp-ct{0%{stroke-dashoffset:20}100%{stroke-dashoffset:-${wpPerimeter - 20}}}
                  @keyframes wp-cg{0%{stroke-dashoffset:28}100%{stroke-dashoffset:-${wpPerimeter - 28}}}
                `}</style>
                <svg width="200" height="28" aria-hidden="true" style={{ position: 'absolute', inset: 0, pointerEvents: 'none' }}>
                  <defs>
                    <filter id="wp-fb" x="-40%" y="-150%" width="180%" height="400%">
                      <feGaussianBlur stdDeviation="1"/>
                    </filter>
                    <filter id="wp-ft" x="-40%" y="-150%" width="180%" height="400%">
                      <feGaussianBlur stdDeviation="2"/>
                    </filter>
                    <filter id="wp-fg" x="-40%" y="-150%" width="180%" height="400%">
                      <feGaussianBlur stdDeviation="3.5"/>
                    </filter>
                  </defs>
                  <rect ref={wpPillRef} x="1.5" y="1.5" width="197" height="25" rx="12.5"
                    fill="none" stroke="#7C6CF3" strokeWidth={7}
                    strokeLinecap="round" strokeOpacity={0.07}
                    strokeDasharray={`68 ${wpPerimeter - 68}`}
                    filter="url(#wp-fg)"
                    style={{ animation: 'wp-cg 2.2s linear infinite' }}
                  />
                  <rect x="1.5" y="1.5" width="197" height="25" rx="12.5"
                    fill="none" stroke="#7C6CF3" strokeWidth={2}
                    strokeLinecap="round" strokeOpacity={0.2}
                    strokeDasharray={`50 ${wpPerimeter - 50}`}
                    filter="url(#wp-ft)"
                    style={{ animation: 'wp-ct 2.2s linear infinite' }}
                  />
                  <rect x="1.5" y="1.5" width="197" height="25" rx="12.5"
                    fill="none" stroke="#7C6CF3" strokeWidth={2}
                    strokeLinecap="round" strokeOpacity={0.6}
                    strokeDasharray={`20 ${wpPerimeter - 20}`}
                    filter="url(#wp-fb)"
                    style={{ animation: 'wp-cb 2.2s linear infinite' }}
                  />
                  <rect x="1.5" y="1.5" width="197" height="25" rx="12.5"
                    fill="none" stroke="#9D95F5" strokeWidth={2.5}
                    strokeLinecap="round" strokeOpacity={1}
                    strokeDasharray={`3 ${wpPerimeter - 3}`}
                    style={{ animation: 'wp-ch 2.2s linear infinite' }}
                  />
                </svg>
                <span style={{
                  position: 'relative',
                  zIndex: 1,
                  display: 'inline-flex', alignItems: 'center', gap: 6,
                  padding: '4px 12px',
                  borderRadius: '999px',
                  background: 'color-mix(in srgb, var(--neural) 10%, transparent)',
                  border: '1px solid color-mix(in srgb, var(--neural) 22%, transparent)',
                  color: 'var(--neural)',
                  fontSize: 'var(--fs-xs)',
                  fontFamily: 'var(--font-mono)',
                  letterSpacing: '0.08em',
                  userSelect: 'none',
                  whiteSpace: 'nowrap',
                }}>
                  {[BRAND.editionLabel, `V${appVersion}`].filter(Boolean).join(' · ')}
                </span>
              </div>
            ) : BRAND.editionLabel ? (
              /* Static pill — no animation until Electron resolves the version (an edition without a label has no pill until then) */
              <span style={{
                display: 'inline-flex', alignItems: 'center', gap: 6,
                padding: '4px 12px',
                borderRadius: '999px',
                background: 'color-mix(in srgb, var(--neural) 10%, transparent)',
                border: '1px solid color-mix(in srgb, var(--neural) 25%, transparent)',
                color: 'var(--neural)',
                fontSize: 'var(--fs-xs)',
                fontFamily: 'var(--font-mono)',
                letterSpacing: '0.08em',
              }}>
                {BRAND.editionLabel}
              </span>
            ) : null}
          </div>
        </div>

        {/* ── What is EVA ── */}
        <section style={{ marginBottom: 52 }}>
          <h2 style={{
            fontSize: 'var(--fs-xl)', fontWeight: 600, color: 'var(--text)',
            marginBottom: 20, paddingBottom: 12,
            borderBottom: '1px solid var(--border)',
          }}>
            What is EVA?
          </h2>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16, color: 'var(--text-2)', fontSize: 'var(--fs-md)', lineHeight: 1.75 }}>
            <p style={{ margin: 0 }}>
              <strong style={{ color: 'var(--text)', fontWeight: 600 }}>EVA</strong>{BRAND.tagline ? <> — <em>{BRAND.tagline}</em> —</> : null} is a provider-agnostic AI agent built for the desktop. Unlike conventional AI tools that lock you to a single model or cloud service, EVA works with virtually any AI provider while keeping your data, conversations, and configurations entirely in your own workspace.
            </p>
            <p style={{ margin: 0 }}>
              The interface is a conversation window — familiar and immediate. Underneath it, an intelligence engine handles intent detection, multi-step planning, tool orchestration, and long-term memory. EVA decides when to act, which tools to call, and when to pause for your approval. You see a streaming response; behind it, an orchestrator is reasoning, acting, and verifying its own work.
            </p>
            <p style={{ margin: 0 }}>
              EVA is designed for everyone — from non-technical users who want a capable assistant with no setup friction, to power users who want fine-grained control over models, tools, agents, hooks, and execution behaviour. Both sit comfortably in the same application.
            </p>
          </div>
        </section>

        {/* ── Why EVA is Different ── */}
        <section style={{ marginBottom: 52 }}>
          <h2 style={{
            fontSize: 'var(--fs-xl)', fontWeight: 600, color: 'var(--text)',
            marginBottom: 20, paddingBottom: 12,
            borderBottom: '1px solid var(--border)',
          }}>
            Why EVA is Different
          </h2>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
            {FEATURES.map(({ icon: Icon, color, dim, border, title, body }) => (
              <div
                key={title}
                style={{
                  background: dim,
                  border: `1px solid ${border}`,
                  borderRadius: 'var(--r-surf)',
                  padding: '20px 22px',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 12 }}>
                  <div style={{
                    width: 34, height: 34,
                    borderRadius: 'var(--r-ctl)',
                    background: `${color}18`,
                    border: `1px solid ${color}30`,
                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                    color, flexShrink: 0,
                  }}>
                    <Icon size={16} />
                  </div>
                  <span style={{ fontSize: 'var(--fs-md)', fontWeight: 600, color: 'var(--text)' }}>{title}</span>
                </div>
                <p style={{ margin: 0, fontSize: 'var(--fs-md)', lineHeight: 1.7, color: 'var(--text-2)' }}>{body}</p>
              </div>
            ))}
          </div>
        </section>

        {/* ── Know Your EVA ── */}
        <section style={{ marginBottom: 52 }}>
          <h2 style={{
            fontSize: 'var(--fs-xl)', fontWeight: 600, color: 'var(--text)',
            marginBottom: 20, paddingBottom: 12,
            borderBottom: '1px solid var(--border)',
          }}>
            Know Your EVA
          </h2>
          <p style={{ margin: '0 0 20px', fontSize: 'var(--fs-md)', color: 'var(--text-2)', lineHeight: 1.7 }}>
            Start with the Getting Started guide to configure your first provider and run your first conversation. The full documentation covers every feature in depth.
          </p>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 14 }}>
            <button
              onClick={() => setViewDocs('01-introduction/01-getting-started')}
              style={{
                display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                padding: '18px 20px',
                background: 'color-mix(in srgb, var(--accent) 6%, transparent)',
                border: '1px solid color-mix(in srgb, var(--accent) 20%, transparent)',
                borderRadius: 'var(--r-surf)',
                cursor: 'pointer',
                textAlign: 'left',
                transition: 'background 150ms, border-color 150ms',
              }}
              onMouseEnter={e => { (e.currentTarget as HTMLButtonElement).style.background = 'color-mix(in srgb, var(--accent) 11%, transparent)'; (e.currentTarget as HTMLButtonElement).style.borderColor = 'color-mix(in srgb, var(--accent) 38%, transparent)' }}
              onMouseLeave={e => { (e.currentTarget as HTMLButtonElement).style.background = 'color-mix(in srgb, var(--accent) 6%, transparent)'; (e.currentTarget as HTMLButtonElement).style.borderColor = 'color-mix(in srgb, var(--accent) 20%, transparent)' }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                <div style={{ width: 34, height: 34, borderRadius: 'var(--r-ctl)', background: 'color-mix(in srgb, var(--accent) 12%, transparent)', border: '1px solid color-mix(in srgb, var(--accent) 25%, transparent)', display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--accent)', flexShrink: 0 }}>
                  <BookOpen size={16} />
                </div>
                <div>
                  <p style={{ margin: 0, fontSize: 'var(--fs-md)', fontWeight: 600, color: 'var(--text)' }}>Getting Started Guide</p>
                  <p style={{ margin: 0, fontSize: 'var(--fs-xs)', color: 'var(--text-3)', marginTop: 2 }}>Configure and run your first conversation</p>
                </div>
              </div>
              <ArrowRight size={16} style={{ color: 'var(--accent)', flexShrink: 0 }} />
            </button>

            <button
              onClick={() => setViewDocs()}
              style={{
                display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                padding: '18px 20px',
                background: 'color-mix(in srgb, var(--neural) 6%, transparent)',
                border: '1px solid color-mix(in srgb, var(--neural) 20%, transparent)',
                borderRadius: 'var(--r-surf)',
                cursor: 'pointer',
                textAlign: 'left',
                transition: 'background 150ms, border-color 150ms',
              }}
              onMouseEnter={e => { (e.currentTarget as HTMLButtonElement).style.background = 'color-mix(in srgb, var(--neural) 11%, transparent)'; (e.currentTarget as HTMLButtonElement).style.borderColor = 'color-mix(in srgb, var(--neural) 38%, transparent)' }}
              onMouseLeave={e => { (e.currentTarget as HTMLButtonElement).style.background = 'color-mix(in srgb, var(--neural) 6%, transparent)'; (e.currentTarget as HTMLButtonElement).style.borderColor = 'color-mix(in srgb, var(--neural) 20%, transparent)' }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                <div style={{ width: 34, height: 34, borderRadius: 'var(--r-ctl)', background: 'color-mix(in srgb, var(--neural) 12%, transparent)', border: '1px solid color-mix(in srgb, var(--neural) 25%, transparent)', display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--neural)', flexShrink: 0 }}>
                  <BookOpen size={16} />
                </div>
                <div>
                  <p style={{ margin: 0, fontSize: 'var(--fs-md)', fontWeight: 600, color: 'var(--text)' }}>Full Documentation</p>
                  <p style={{ margin: 0, fontSize: 'var(--fs-xs)', color: 'var(--text-3)', marginTop: 2 }}>All features, concepts, and configuration</p>
                </div>
              </div>
              <ArrowRight size={16} style={{ color: 'var(--neural)', flexShrink: 0 }} />
            </button>
          </div>
        </section>

        {/* ── Disclaimer ── (an edition without a legal notice leaves the whole section out) */}
        {BRAND.noticeBody && <section style={{ marginBottom: 40 }}>
          <div style={{
            padding: '18px 22px',
            background: 'color-mix(in srgb, var(--warn) 5%, transparent)',
            border: '1px solid color-mix(in srgb, var(--warn) 18%, transparent)',
            borderRadius: 'var(--r-ctl)',
            borderLeft: '3px solid color-mix(in srgb, var(--warn) 50%, transparent)',
          }}>
            <p style={{ margin: 0, fontSize: 'var(--fs-sm)', lineHeight: 1.7, color: 'var(--text-3)' }}>
              {BRAND.noticeTitle && <strong style={{ color: 'var(--warn)', fontWeight: 600 }}>{BRAND.noticeTitle}</strong>}
              {BRAND.noticeBody}
            </p>
          </div>
        </section>}

        {/* ── Version Summary ── (only where the build ships release notes) */}
        {hasChangelog && <div style={{ display: 'flex', justifyContent: 'center', marginBottom: 32 }}>
          <button
            onClick={() => setShowWhatsNew(appVersion ?? '')}
            style={{
              display: 'inline-flex', alignItems: 'center', gap: 7,
              padding: '8px 18px',
              borderRadius: '999px',
              border: '1px solid color-mix(in srgb, var(--neural) 28%, transparent)',
              background: 'transparent',
              color: 'color-mix(in srgb, var(--neural) 70%, transparent)',
              fontSize: 'var(--fs-xs)',
              cursor: 'pointer',
              transition: 'background 150ms, border-color 150ms, color 150ms',
              fontFamily: 'inherit',
            }}
            onMouseEnter={e => {
              const b = e.currentTarget
              b.style.background = 'color-mix(in srgb, var(--neural) 10%, transparent)'
              b.style.borderColor = 'color-mix(in srgb, var(--neural) 50%, transparent)'
              b.style.color = 'var(--neural)'
            }}
            onMouseLeave={e => {
              const b = e.currentTarget
              b.style.background = 'transparent'
              b.style.borderColor = 'color-mix(in srgb, var(--neural) 28%, transparent)'
              b.style.color = 'color-mix(in srgb, var(--neural) 70%, transparent)'
            }}
          >
            <Sparkles size={12} />
            Version Summary
          </button>
        </div>}

        {/* ── Footer ── */}
        <div style={{ textAlign: 'center', paddingTop: 8 }}>
          <p style={{ margin: 0, fontSize: 'var(--fs-xs)', color: 'var(--text-3)', letterSpacing: '0.04em' }}>
            {[BRAND.footerLead, [BRAND.editionLabel, appVersion ? `V${appVersion}` : null].filter(Boolean).join(' ')].filter(Boolean).join(' · ')}
          </p>
        </div>

      </div>
      </div>
    </div>
  )
}
