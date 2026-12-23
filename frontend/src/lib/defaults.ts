import type { DefaultKind } from '@/types/api'

// ORG-01: words for EVA's default agents, skills and MCP servers, shared by the three screens.

export const DEFAULT_NOUN: Record<DefaultKind, string> = { agent: 'agent', skill: 'skill', mcp: 'MCP server' }

/** The confirmation line for deleting a default. */
export const deleteDefaultText = (kind: DefaultKind, name: string) =>
  `Delete EVA's default ${DEFAULT_NOUN[kind]} “${name}”? It stays deleted through updates until you restore it under Deleted defaults.`

/** The same, for a dialog whose heading already asks "Delete …?". */
export const deleteDefaultNote = (kind: DefaultKind) =>
  `It is one of EVA's default ${DEFAULT_NOUN[kind]}s. It stays deleted through updates until you restore it under Deleted defaults.`
