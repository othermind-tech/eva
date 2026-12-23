import { REASONING_LEVELS } from '@/types/api'

// The level a model with fewer levels than EVA's full scale should use instead of `requested`.
// Mirrors the backend's snap_to_nearest_level (core/providers/reasoning_support.py) on purpose, so the
// level the UI picks is the one the server would pick: the closest on the scale, and on a tie the one
// listed first (the lower). Used so the UI never holds a level the model does not offer.
export function snapReasoningLevel(requested: string, available: string[]): string {
  if (available.includes(requested)) return requested
  const at = (l: string) => REASONING_LEVELS.indexOf(l as (typeof REASONING_LEVELS)[number])
  const want = at(requested)
  if (want === -1) return available[Math.floor(available.length / 2)]
  return available.reduce((best, lvl) => (Math.abs(at(lvl) - want) < Math.abs(at(best) - want) ? lvl : best))
}

// The level EVA falls back to for a model that always reasons when none is set (the backend's default).
export const ALWAYS_ON_DEFAULT_LEVEL = 'medium'
