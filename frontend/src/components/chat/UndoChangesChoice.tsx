import { useRewindPreview } from '@/hooks/useRewindPreview'

// Edit and retry cut the conversation and send again. They keep the files and other changes EVA made in the removed
// turns (EVA is told what is still in place). This choice is only offered when those turns did make changes that can
// be put back, so most edits and retries never see it. Default: keep the changes.
export default function UndoChangesChoice({
  conversationId, messageId, checked, onChange,
}: { conversationId: string | null; messageId: string; checked: boolean; onChange: (v: boolean) => void }) {
  const { data } = useRewindPreview(conversationId, messageId)
  if (!data?.has_changes) return null
  const n = data.files.length + data.entities.length
  return (
    <label
      className="flex items-start gap-2"
      style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-2)', lineHeight: 1.5, cursor: 'pointer' }}
      title="Off: the files and other changes stay as they are now, and EVA is told what is still in place."
    >
      <input type="checkbox" checked={checked} onChange={e => onChange(e.target.checked)} style={{ marginTop: 3 }} />
      <span>
        Also undo the {n === 1 ? 'change' : `${n} changes`} EVA made after this message
        <span style={{ color: 'var(--text-3)' }}> (off: {n === 1 ? 'it stays as it is' : 'they stay as they are'} now)</span>
      </span>
    </label>
  )
}
