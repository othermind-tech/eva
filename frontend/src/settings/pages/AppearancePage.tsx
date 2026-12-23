import { Segmented, SettingRow, useAppearance, type Accent } from '@/ui'
import { Page } from '../Page'

const ACCENTS: { value: Accent; label: string; swatch: string }[] = [
  { value: 'default', label: 'Sky', swatch: '#3aa8e0' }, { value: 'blue', label: 'Blue', swatch: '#4c8dff' }, { value: 'violet', label: 'Violet', swatch: '#9b84f5' },
  { value: 'green', label: 'Green', swatch: '#3fb984' }, { value: 'amber', label: 'Amber', swatch: '#d9972b' },
]

/** Settings > Appearance: theme, accent, density and text size. Kept on this computer; applied at once. */
export default function AppearancePage() {
  const ap = useAppearance()
  return (
    <Page title="Appearance" lead="How EVA looks on this computer. Changes apply at once.">
      <SettingRow rowId="theme" title="Theme" scope="This computer" help="System follows your operating system."
        control={<Segmented label="Theme" value={ap.theme} onChange={ap.setTheme} options={[{ value: 'system', label: 'System' }, { value: 'dark', label: 'Dark' }, { value: 'light', label: 'Light' }]} />} />

      <SettingRow rowId="accent" title="Accent colour" scope="This computer" help="Used for the main button, selected items and links."
        control={
          <div className="u-row" role="group" aria-label="Accent colour">
            {ACCENTS.map(a => (
              <button key={a.value} type="button" className="u-swatch" aria-label={a.label} aria-pressed={ap.accent === a.value} style={{ background: a.swatch }} onClick={() => ap.setAccent(a.value)} />
            ))}
          </div>} />

      <SettingRow rowId="density" title="Density" scope="This computer" help="How much space there is between rows and around controls."
        control={<Segmented label="Density" value={ap.density} onChange={ap.setDensity} options={[{ value: 'compact', label: 'Compact' }, { value: 'normal', label: 'Normal' }, { value: 'comfy', label: 'Comfortable' }]} />} />

      <SettingRow rowId="text-size" title="Text size" scope="This computer" help="Larger text for easier reading."
        control={<Segmented label="Text size" value={ap.text} onChange={ap.setText} options={[{ value: 'normal', label: 'Normal' }, { value: 'large', label: 'Large' }]} />} />
    </Page>
  )
}
