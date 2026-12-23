import { useCallback, useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { CheckCircle2, KeyRound, Loader2 } from 'lucide-react'
import { authApi } from '@/api/auth'
import { memoryApi } from '@/api/memory'
import { useAuthStore } from '@/store/authStore'
import { useSessionStore } from '@/store/sessionStore'
import { TZ_LIST } from '@/components/profile/profileConstants'
import ChangePasswordModal from '@/components/profile/ChangePasswordModal'
import { Button, Input, SettingRow, Textarea } from '@/ui'
import LanguagePicker from '../LanguagePicker'
import { Page } from '../Page'

const AUTOSAVE_MS = 1200
type SaveState = 'clean' | 'dirty' | 'saving' | 'saved' | 'error'

/**
 * Settings > Account (profile). Fields save by themselves: shortly after you stop typing and as soon as you leave a field, and "Save now" is always there.
 * Language, location and time zone are session settings, saved by the session autosave hook. Password change stays an explicit action in its own dialog.
 */
export default function AccountPage() {
  const username = useAuthStore(s => s.username)
  const qc = useQueryClient()
  const sessionConfig = useSessionStore(s => s.config)
  const setSessionConfig = useSessionStore(s => s.setConfig)

  const { data: me, isLoading } = useQuery({ queryKey: ['me'], queryFn: authApi.getMe })
  const { data: facts } = useQuery({ queryKey: ['userFacts'], queryFn: memoryApi.getUserFacts })

  const [fullName, setFullName] = useState('')
  const [preferred, setPreferred] = useState('')
  const [description, setDescription] = useState('')
  const [state, setState] = useState<SaveState>('clean')
  const [error, setError] = useState<string | null>(null)
  const [pwdOpen, setPwdOpen] = useState(false)
  const [saved, setSaved] = useState({ fullName: '', preferred: '', description: '' })
  const loaded = useRef({ me: false, facts: false })

  useEffect(() => { if (me && !loaded.current.me) { loaded.current.me = true; setFullName(me.full_name ?? ''); setDescription(me.description ?? ''); setSaved(s => ({ ...s, fullName: me.full_name ?? '', description: me.description ?? '' })) } }, [me])
  useEffect(() => {
    if (!facts || loaded.current.facts) return
    loaded.current.facts = true
    const f = facts.find(x => x.slot_key === 'user.name')
    if (f) { setPreferred(f.fact); setSaved(s => ({ ...s, preferred: f.fact })) }
  }, [facts])

  const { mutate: save } = useMutation({
    mutationFn: async (v: { fullName: string; preferred: string; description: string }) => {
      // Only the profile is saved here. Language, location and time zone are session settings, saved by the app-wide session autosave; saving the
      // session from this page as well (as the old Save button did) made the profile show "failed" whenever the session had no valid provider yet.
      await authApi.updateProfile({ full_name: v.fullName || null, preferred_name: v.preferred || null, description: v.description || null })
      return v
    },
    onMutate: () => { setState('saving'); setError(null) },
    onSuccess: v => { setSaved(v); qc.invalidateQueries({ queryKey: ['me'] }); setState('saved') },
    onError: () => { setState('error'); setError('Failed to save profile. Please try again.') },
  })

  const isDirty = fullName !== saved.fullName || preferred !== saved.preferred || description !== saved.description
  const saveNow = useCallback(() => save({ fullName, preferred, description }), [save, fullName, preferred, description])

  // Autosave: a short pause after the last keystroke.
  useEffect(() => {
    if (!isDirty || !loaded.current.me) return
    setState(s => (s === 'saving' ? s : 'dirty'))
    const t = setTimeout(saveNow, AUTOSAVE_MS)
    return () => clearTimeout(t)
  }, [isDirty, fullName, preferred, description, saveNow])

  const onBlur = () => { if (isDirty && state !== 'saving') saveNow() }

  const timezone = sessionConfig.user_timezone ?? (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone } catch { return 'UTC' } })()

  return (
    <Page title="Account" lead="Basic details EVA uses to personalise responses, schedule daemons, and format timestamps." session>
      <div className="u-row" style={{ padding: '4px 0 12px' }}>
        <span className="u-avatar" style={{ width: 44, height: 44, fontSize: 'var(--fs-lg)' }}>{(username?.[0] ?? '?').toUpperCase()}</span>
        <div><div style={{ fontWeight: 600 }}>{username ?? 'User'}</div><div className="u-faint u-mono">{username ?? 'user'}@local · ready</div></div>
      </div>

      <div className="u-savebar" role="status">
        {state === 'saving' ? <><Loader2 size={14} className="u-spin" /> Saving…</>
          : state === 'error' ? <span style={{ color: 'var(--bad)' }}>{error}</span>
          : state === 'dirty' ? <>Unsaved changes</>
          : <><CheckCircle2 size={14} style={{ color: 'var(--ok)' }} /> All changes saved</>}
        <span className="u-grow" />
        <Button size="sm" onClick={saveNow} disabled={isLoading || state === 'saving' || (!isDirty && state !== 'error')}>Save now</Button>
      </div>

      <SettingRow rowId="full-name" title="Full name" help="Your formal name, shown in profile and reports."
        control={<Input value={fullName} onChange={e => setFullName(e.target.value)} onBlur={onBlur} placeholder="e.g. Alex Morgan" aria-label="Full name" />} />
      <SettingRow rowId="preferred-name" title="Preferred name" help="The name EVA uses in conversation. Leave blank to use first name from Full Name."
        control={<Input value={preferred} onChange={e => setPreferred(e.target.value)} onBlur={onBlur} placeholder="e.g. Alex" aria-label="Preferred name" />} />
      <SettingRow rowId="password" title="Password" help="Change the password you sign in with."
        control={<Button onClick={() => setPwdOpen(true)}><KeyRound size={14} /> Update Password</Button>} />
      <SettingRow rowId="about-you" title="About you" help="Add any information about yourself: your role, expertise, working hours, preferences, or anything else you'd like EVA to know about you." block>
        <Textarea rows={4} value={description} onChange={e => setDescription(e.target.value)} onBlur={onBlur} aria-label="About you" placeholder="Add any information about yourself" />
      </SettingRow>

      <SettingRow rowId="language" title="Language" help="The language EVA replies in. EVA formats dates, units, and responses in this language. The app's own text stays in English."
        control={<LanguagePicker value={sessionConfig.user_language ?? null} onChange={v => setSessionConfig({ user_language: v })} />} />
      <SettingRow rowId="location" title="Location" help="Used for context-aware answers (weather, local time, etc.). Include city and country for the most accurate results. Plain text on purpose: nothing you type here leaves your device for a lookup."
        control={<Input value={sessionConfig.user_location ?? ''} onChange={e => setSessionConfig({ user_location: e.target.value || null })} placeholder="e.g. Berlin, Germany" autoComplete="off" spellCheck={false} aria-label="Location" />} />
      <SettingRow rowId="timezone" title="Time zone" help="Determines how daemon schedules and timestamps are displayed."
        control={
          <select className="u-field" aria-label="Time zone" value={timezone} onChange={e => setSessionConfig({ user_timezone: e.target.value || null })}>
            {TZ_LIST.map(tz => <option key={tz} value={tz}>{tz.replace(/_/g, ' ')}</option>)}
          </select>} />

      {pwdOpen && <ChangePasswordModal onClose={() => setPwdOpen(false)} />}
    </Page>
  )
}
