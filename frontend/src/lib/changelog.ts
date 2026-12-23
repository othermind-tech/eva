/**
 * What's New shows one version's section of docs/CHANGELOG.md: the lines from the heading `## v<version> ...` to the next `## ` heading.
 * The match is exact on the version number (a plain prefix match let "0.0.1" pick the `## v0.0.11` section, "1.0.1" pick `## v1.0.10`),
 * and a four-part version form is accepted either way ("1.0.0.0" finds `## v1.0.0`, "1.0.0" finds `## v1.0.0.0`).
 * Nothing found: the whole file, as before.
 */
export function extractVersionSection(markdown: string, version: string): string {
  const lines = markdown.split('\n')
  const v = version.trim().replace(/^v/i, '')
  const candidates = [...new Set([v, v.replace(/(\.0)+$/, ''), `${v}.0`])].filter(Boolean)
  const heading = (l: string): string | null => {
    const m = /^## v(\d+(?:\.\d+)*)(?![\d.])/.exec(l)
    return m ? m[1] : null
  }
  const startIdx = lines.findIndex(l => { const h = heading(l); return h !== null && candidates.includes(h) })
  if (startIdx === -1) return markdown
  const endIdx = lines.findIndex((l, i) => i > startIdx && l.startsWith('## '))
  return lines.slice(startIdx, endIdx === -1 ? undefined : endIdx).join('\n')
}

/**
 * Whether the build ships a document from the docs folder (copied in at build time, so it cannot appear or vanish while the app runs): asked once
 * per path. A missing file is answered with the app's own page (HTML) or an error, never with the document. An edition may ship without some of
 * them (a build may have no changelog), and the entries that open them are then not offered.
 */
const known = new Map<string, Promise<boolean>>()
export function docExists(path: string): Promise<boolean> {
  let p = known.get(path)
  if (!p) {
    p = fetch(path)
      .then(r => (!r.ok || (r.headers.get('content-type') || '').includes('text/html') ? false : r.text().then(t => t.trim().length > 0)))
      .catch(() => false)
    known.set(path, p)
  }
  return p
}

export const CHANGELOG_URL = '/docs/CHANGELOG.md'
export const PRIVACY_URL = '/docs/PRIVACY.md'
/** Whether this build has release notes at all. */
export const hasChangelog = (): Promise<boolean> => docExists(CHANGELOG_URL)
