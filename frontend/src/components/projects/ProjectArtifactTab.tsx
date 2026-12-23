import { Loader2 } from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import { projectsApi } from '@/api/projects'
import type { ArtifactType } from '@/api/projects'
import JournalView from './JournalView'

export default function ProjectArtifactTab({ projectId, type }: { projectId: string; type: ArtifactType }) {
  const { data, isLoading, isError } = useQuery({
    queryKey: ['project-artifact', projectId, type],
    queryFn:  () => projectsApi.getArtifact(projectId, type),
    retry: false,
    staleTime: 30_000,
  })
  if (isLoading) return <div className="flex items-center gap-2 text-xs py-4" style={{ color: 'var(--text-3)' }}><Loader2 size={12} className="u-spin" /> Loading…</div>
  if (isError || !data) return <p className="text-xs py-2" style={{ color: 'var(--text-3)' }}>Not available</p>
  // S-17: the journal says what the project memory changed after each run: readable, not one long string
  if (type === 'journal' && typeof data === 'string') return <JournalView text={data} projectId={projectId} />
  return (
    <pre
      className="text-xs leading-relaxed whitespace-pre-wrap rounded-xl p-4"
      style={{
        background: 'var(--surface-1)',
        border: '1px solid var(--border)',
        color: 'var(--text-2)',
        fontFamily: 'var(--font-mono)',
        fontSize: 'var(--fs-xs)',
      }}
    >
      {typeof data === 'string' ? data : JSON.stringify(data, null, 2)}
    </pre>
  )
}
