import { useEffect, useState } from 'react'
import { create } from 'zustand'

/* Appearance preferences (theme, accent, density, text size). Stored in localStorage (this computer only) and applied to <html>.
   public/theme-boot.js applies the same keys before first paint; keep the two in sync. */

export type ThemeMode = 'system' | 'dark' | 'light'
export type Accent = 'default' | 'blue' | 'violet' | 'green' | 'amber'
export type Density = 'compact' | 'normal' | 'comfy'
export type TextSize = 'normal' | 'large'

interface AppearanceState {
  theme: ThemeMode
  accent: Accent
  density: Density
  text: TextSize
  setTheme: (v: ThemeMode) => void
  setAccent: (v: Accent) => void
  setDensity: (v: Density) => void
  setText: (v: TextSize) => void
}

const read = <T extends string>(key: string, fallback: T, allowed: readonly T[]): T => {
  try { const v = localStorage.getItem('eva_ui_' + key) as T | null; return v && allowed.includes(v) ? v : fallback } catch { return fallback }
}
const write = (key: string, v: string) => { try { localStorage.setItem('eva_ui_' + key, v) } catch { /* private mode: not persisted */ } }

const prefersLight = () => typeof window !== 'undefined' && !!window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches
export const resolveTheme = (m: ThemeMode): 'dark' | 'light' => (m === 'system' ? (prefersLight() ? 'light' : 'dark') : m)

function apply(s: Pick<AppearanceState, 'theme' | 'accent' | 'density' | 'text'>) {
  const d = document.documentElement
  d.setAttribute('data-theme', resolveTheme(s.theme))
  d.setAttribute('data-accent', s.accent)
  d.setAttribute('data-density', s.density)
  d.setAttribute('data-text', s.text)
}

export const useAppearance = create<AppearanceState>(set => ({
  theme: read<ThemeMode>('theme', 'system', ['system', 'dark', 'light']),
  accent: read<Accent>('accent', 'default', ['default', 'blue', 'violet', 'green', 'amber']),
  density: read<Density>('density', 'normal', ['compact', 'normal', 'comfy']),
  text: read<TextSize>('text', 'normal', ['normal', 'large']),
  setTheme: v => { write('theme', v); set({ theme: v }) },
  setAccent: v => { write('accent', v); set({ accent: v }) },
  setDensity: v => { write('density', v); set({ density: v }) },
  setText: v => { write('text', v); set({ text: v }) },
}))

/** Call once at start-up: keeps <html> in step with the store and with the operating system when the mode is "system". */
export function initAppearance() {
  apply(useAppearance.getState())
  useAppearance.subscribe(apply)
  if (window.matchMedia) {
    window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => {
      if (useAppearance.getState().theme === 'system') apply(useAppearance.getState())
    })
  }
}

/** The theme actually in effect ("system" resolved), re-rendering when the operating system changes while the mode is "system". */
export function useResolvedTheme(): 'dark' | 'light' {
  const theme = useAppearance(s => s.theme)
  const [sysLight, setSysLight] = useState(prefersLight())
  useEffect(() => {
    if (!window.matchMedia) return
    const mq = window.matchMedia('(prefers-color-scheme: light)')
    const on = () => setSysLight(mq.matches)
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [])
  return theme === 'system' ? (sysLight ? 'light' : 'dark') : theme
}

/** The EVA icon for the current theme: the white parts of the default icon vanish on a light background, so light uses the on-white version. */
export const logoFor = (resolved: 'dark' | 'light') => (resolved === 'light' ? '/eva-icon-color-on-white.svg' : '/eva-icon.svg')
