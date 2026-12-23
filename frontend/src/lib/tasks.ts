import type { TaskItem, TaskStatus } from '@/types/api'
import type { TaskListUI } from '@/store/chatStore'
import { laneKey } from './delegation'

// The checklist of a run (T-04). The main agent's list is ("orchestrator", no parent call); a subagent's list is named by its delegation.
export const MAIN_AGENT = 'orchestrator'
export const mainKey = laneKey(MAIN_AGENT, null)

/** The main agent's list of a message: the checklist the user sees. */
export const mainList = (tasks?: Record<string, TaskListUI>): TaskListUI | undefined => tasks?.[mainKey]

/** Dropped items are not part of the count: the model decided not to do them. */
export const countable = (items: TaskItem[]): TaskItem[] => items.filter(i => i.status !== 'dropped')
export const doneCount = (items: TaskItem[]): number => countable(items).filter(i => i.status === 'done').length

/** What is happening now: the open item, else the next one that has not started. */
export const currentItem = (items: TaskItem[]): TaskItem | undefined => items.find(i => i.status === 'in_progress') ?? items.find(i => i.status === 'pending')

const WORDS: Partial<Record<TaskStatus, string>> = { dropped: 'dropped', failed: 'failed', skipped: 'skipped', not_finished: 'not finished' }
/** A word for a status that is not obvious from its icon (colour and icon never carry the meaning alone). */
export const statusWord = (s: TaskStatus): string | undefined => WORDS[s]

/** An item that is still open when the run ended is "not finished" (the backend says so with final: true; this covers a run that ended without it). */
export const closeItems = (items: TaskItem[]): TaskItem[] => items.map(i => (i.status === 'pending' || i.status === 'in_progress' ? { ...i, status: 'not_finished' as const } : i))
