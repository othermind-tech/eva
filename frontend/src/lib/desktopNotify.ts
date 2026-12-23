// A Windows banner for something that waits for the user, raised only while EVA is not the window in front.
// The banner leaves by itself; the in-app card and the "alerts" button stay the record. A click only brings
// EVA forward: it never answers or approves anything.

const shown = new Set<string>()

// The key (`chat-card:<token>` and the like, 46 to 54 characters) must not be the banner's `tag`: measured on the installed app, Windows
// silently drops a banner whose tag is 46 characters or longer. The tag only lets the system replace a repeat of the same banner, so a short
// hash of the key does the same job: "eva-" and eight hex digits, 12 characters.
export function bannerTag(key: string): string {
  let h = 0x811c9dc5                                  // FNV-1a, 32 bits
  for (let i = 0; i < key.length; i++) { h ^= key.charCodeAt(i); h = Math.imul(h, 0x01000193) }
  return `eva-${(h >>> 0).toString(16).padStart(8, '0')}`
}

export function notifyDesktop(key: string, title: string, body?: string): void {
  if (typeof window === 'undefined' || !('Notification' in window) || document.hasFocus() || shown.has(key)) return
  shown.add(key)
  const show = () => {
    try {
      const n = new Notification(title, { body, tag: bannerTag(key) })
      n.onclick = () => { window.focus(); n.close() }
    } catch { /* the system refused: the in-app alert is still there */ }
  }
  if (Notification.permission === 'granted') show()
  else if (Notification.permission === 'default') void Notification.requestPermission().then(p => { if (p === 'granted') show() })
}
