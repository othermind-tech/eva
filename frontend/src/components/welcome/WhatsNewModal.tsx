import { useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Sparkles, ChevronLeft } from 'lucide-react'
import { Button, Dialog } from '@/ui'
import { useChatStore } from '@/store/chatStore'
import { CHANGELOG_URL, extractVersionSection } from '@/lib/changelog'

export default function WhatsNewModal() {
  const showWhatsNew    = useChatStore(s => s.showWhatsNew)
  const whatsNewVersion = useChatStore(s => s.whatsNewVersion)
  const dismissWhatsNew = useChatStore(s => s.dismissWhatsNew)

  const [sectionContent, setSectionContent] = useState<string | null>(null)
  const [fullContent,    setFullContent]    = useState<string | null>(null)
  const [showFull,       setShowFull]       = useState(false)
  const [unavailable,    setUnavailable]    = useState(false)
  const scrollRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!showWhatsNew) { setShowFull(false); return }
    setSectionContent(null)
    setFullContent(null)
    setUnavailable(false)
    fetch(CHANGELOG_URL)
      .then(r => {
        if (!r.ok) return null
        const ct = r.headers.get('content-type') || ''
        if (ct.includes('text/html')) return null
        return r.text()
      })
      .then(text => {
        if (!text) { setUnavailable(true); return }
        setFullContent(text)
        setSectionContent(whatsNewVersion ? extractVersionSection(text, whatsNewVersion) : text)
      })
      .catch(() => setUnavailable(true))
  }, [showWhatsNew, whatsNewVersion])

  // Reset scroll to top when toggling between section and full view
  const handleShowFull = () => {
    setShowFull(true)
    scrollRef.current?.scrollTo({ top: 0 })
  }

  const handleBackToVersion = () => {
    setShowFull(false)
    scrollRef.current?.scrollTo({ top: 0 })
  }

  if (!showWhatsNew) return null

  const displayContent = showFull ? fullContent : sectionContent
  const headerTitle = showFull
    ? 'Full Changelog'
    : `What's New in EVA${whatsNewVersion ? ` v${whatsNewVersion}` : ''}`

  return (
    <Dialog open onOpenChange={o => { if (!o) dismissWhatsNew() }} title={headerTitle} icon={<Sparkles size={14} />} width={640}
      footer={<>
        {showFull ? (
          <Button variant="ghost" onClick={handleBackToVersion}><ChevronLeft size={14} /> Back to v{whatsNewVersion}</Button>
        ) : unavailable ? null : (
          <Button variant="ghost" onClick={handleShowFull}>See full changelog</Button>
        )}
        <span className="u-grow" />
        <Button variant="primary" onClick={dismissWhatsNew}>Got it</Button>
      </>}>
      <div ref={scrollRef}>
        {displayContent ? (
          <div className="eva-changelog"><ReactMarkdown remarkPlugins={[remarkGfm]}>{displayContent}</ReactMarkdown></div>
        ) : (
          <p className="u-faint" style={{ margin: 0 }}>{unavailable ? 'Release notes are not available for this version.' : 'Loading release notes…'}</p>
        )}
      </div>
    </Dialog>
  )
}
