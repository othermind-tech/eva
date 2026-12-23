import { Tag, Star, Briefcase, Cpu, Globe, BookOpen, Heart, Lightbulb, Brain } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'

export interface CatStyle {
  icon:  LucideIcon
  color: string
  bg:    string
}

export const CAT_STYLES: Record<string, CatStyle> = {
  skills:       { icon: Cpu,       color: 'var(--accent)', bg: 'color-mix(in srgb, var(--accent) 12%, transparent)'   },
  preferences:  { icon: Star,      color: 'var(--warn)',       bg: 'color-mix(in srgb, var(--warn) 12%, transparent)'  },
  work:         { icon: Briefcase, color: 'var(--neural)',      bg: 'color-mix(in srgb, var(--neural) 12%, transparent)' },
  personal:     { icon: Heart,     color: 'var(--bad)',      bg: 'color-mix(in srgb, var(--bad) 10%, transparent)'  },
  knowledge:    { icon: BookOpen,  color: 'var(--ok)',     bg: 'color-mix(in srgb, var(--ok) 10%, transparent)'   },
  ideas:        { icon: Lightbulb, color: 'var(--warn)',       bg: 'color-mix(in srgb, var(--warn) 10%, transparent)'  },
  global:       { icon: Globe,     color: 'var(--neural)',      bg: 'color-mix(in srgb, var(--neural) 10%, transparent)' },
}

const ALL_CAT_STYLE: CatStyle = {
  icon:  Brain,
  color: 'var(--neural)',
  bg:    'color-mix(in srgb, var(--neural) 12%, transparent)',
}

const DEFAULT_CAT_STYLE: CatStyle = {
  icon:  Tag,
  color: 'var(--neural)',
  bg:    'color-mix(in srgb, var(--neural) 10%, transparent)',
}

export function getCatStyle(cat: string): CatStyle {
  if (cat === 'all') return ALL_CAT_STYLE
  return CAT_STYLES[cat.toLowerCase()] ?? DEFAULT_CAT_STYLE
}
