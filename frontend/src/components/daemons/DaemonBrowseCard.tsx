import { Clock } from 'lucide-react'

export default function DaemonBrowseCard() {
  return (
    <div className="flex flex-col items-center justify-center min-h-[60vh] gap-4 px-6 select-none">
      <div
        className="w-16 h-16 rounded-2xl flex items-center justify-center mb-2"
        style={{
          background: 'color-mix(in srgb, var(--accent) 8%, transparent)',
          border: '1px solid color-mix(in srgb, var(--accent) 20%, transparent)',
          boxShadow: 'none',
        }}
      >
        <Clock size={30} style={{ color: 'var(--accent)' }} />
      </div>
      <div className="text-center">
        <p
          className="font-semibold tracking-tight"
          style={{ fontSize: 'var(--fs-display)', color: 'var(--text)', lineHeight: 1.15 }}
        >
          Daemon Mode
        </p>
        <p
          className="mt-2"
          style={{ fontSize: 'var(--fs-md)', color: 'var(--text-3)', letterSpacing: '0.01em' }}
        >
          Create or select a daemon
        </p>
      </div>
      <p
        className="text-center max-w-xs"
        style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-3)', lineHeight: 1.65, marginTop: '0.5rem' }}
      >
        Daemons run on a schedule or via webhook — autonomously, without user input.
        Click <strong style={{ color: 'var(--accent)' }}>Monitor</strong> on any daemon to view its last execution here.
      </p>
    </div>
  )
}
