import { useEffect, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { ShieldCheck } from 'lucide-react'
import { Button, Dialog } from '@/ui'
import { PRIVACY_URL } from '@/lib/changelog'

/**
 * The privacy policy, shown as plain text inside the app (the About row also prints the public address it is published at, as text; nothing links to it). The text is the docs team's docs/PRIVACY.md, copied
 * into the app at build time like CHANGELOG.md (vite.config.ts) and rendered the way What's New is. Links in it are drawn as plain text: the
 * desktop app must not open anything from here.
 */
export default function PrivacyDialog({ onClose }: { onClose: () => void }) {
  const [text, setText] = useState<string | null>(null)
  const [unavailable, setUnavailable] = useState(false)

  useEffect(() => {
    fetch(PRIVACY_URL)
      .then(r => {
        if (!r.ok) return null
        // a missing file is answered with the app's own page (HTML), not an error
        if ((r.headers.get('content-type') || '').includes('text/html')) return null
        return r.text()
      })
      .then(t => { if (t) setText(t); else setUnavailable(true) })
      .catch(() => setUnavailable(true))
  }, [])

  return (
    <Dialog open onOpenChange={o => { if (!o) onClose() }} title="Privacy policy" icon={<ShieldCheck size={14} />} width={640}
      footer={<><span className="u-grow" /><Button variant="primary" onClick={onClose}>Close</Button></>}>
      {text ? (
        <div className="eva-changelog">
          <ReactMarkdown remarkPlugins={[remarkGfm]} components={{ a: ({ children }) => <span>{children}</span> }}>{text}</ReactMarkdown>
        </div>
      ) : (
        <p className="u-faint" style={{ margin: 0 }}>{unavailable ? 'The privacy policy is not available in this build.' : 'Loading…'}</p>
      )}
    </Dialog>
  )
}
