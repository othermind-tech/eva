import { createContext, useContext } from 'react'

/** Lets any screen ask the shell to reveal the sidebar (on narrow windows it is a drawer; on wide ones it is always visible). */
export const WorkspaceCtx = createContext<() => void>(() => {})
export const useOpenWorkspace = () => useContext(WorkspaceCtx)
