import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { sessionApi } from '@/api/session'
import { extractErrorDetail, isUnreachableError } from '@/lib/errors'
import type { AttachmentDeleteChoice } from '@/types/api'
import { Button, Segmented, SettingRow } from '@/ui'

// DB-05 — "When I delete a conversation": what happens to the library files only that conversation used. The delete dialog asks each time
// unless the user ticked "Always do this"; this is where that standing answer is seen and changed back. Saved with PATCH /session/permissions
// (not the session autosave). `ask` with no answer always keeps the files, so nothing is deleted without a decision.

const HELP: Record<AttachmentDeleteChoice, string> = {
  ask:    'EVA asks which of the files only that conversation used should be deleted too. Files another conversation also uses are always kept.',
  delete: 'The files only that conversation used are deleted with it. Files another conversation also uses are kept.',
  keep:   'The files stay in your file library. You can delete them there later.',
}

export default function DeleteFilesRow() {
  const queryClient = useQueryClient()
  const { data, isError, error, refetch } = useQuery({ queryKey: ['session-permissions'], queryFn: sessionApi.getPermissions, staleTime: 0 })
  const [message, setMessage] = useState<string | null>(null)
  const value: AttachmentDeleteChoice = data?.attachment_delete_choice ?? 'ask'

  const { mutate, isPending, variables } = useMutation({
    mutationFn: (v: AttachmentDeleteChoice) => sessionApi.updatePermissions({ attachment_delete_choice: v }),
    onSuccess: (res, v) => {
      queryClient.setQueryData(['session-permissions'], (old: typeof data) => (old ? { ...old, attachment_delete_choice: res.attachment_delete_choice ?? v } : old))
      setMessage(null)
    },
    onError: err => {
      const e = err as { status?: number; detail?: { error_code?: string } | string }
      setMessage(isUnreachableError(err) ? "Couldn't reach the server. Check your connection and try again."
        : e.status === 424 && typeof e.detail === 'object' && e.detail?.error_code === 'provider_not_configured' ? 'Choose a model first (Settings, Models and providers), then change this setting.'
        : extractErrorDetail(err, 'Could not save the setting.'))
    },
  })
  const shown: AttachmentDeleteChoice = isPending && variables ? variables : value

  return (
    <SettingRow rowId="attachment-delete-choice" block title="When I delete a conversation"
      help={<>A file you add to a chat goes into your file library, and the conversation only uses it. {HELP[shown]}</>}
      control={isError ? (
        <span className="u-row u-risk-msg u-bad">{isUnreachableError(error) ? "Couldn't reach the server." : extractErrorDetail(error, 'Could not load the setting.')} <Button size="sm" onClick={() => { void refetch() }}>Try again</Button></span>
      ) : (
        <Segmented<AttachmentDeleteChoice> label="When I delete a conversation" value={shown} onChange={v => { if (v !== value) { setMessage(null); mutate(v) } }}
          options={[{ value: 'ask', label: 'Ask me' }, { value: 'delete', label: 'Delete its files' }, { value: 'keep', label: 'Keep its files' }]} />
      )}>
      {message && <div className="u-inline-note u-bad" role="alert">{message}</div>}
    </SettingRow>
  )
}
