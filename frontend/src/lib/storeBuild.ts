/**
 * A packaged (MSIX) install is updated by the system, not by the app, so it shows no "update available" or "restart to update" anywhere.
 * The desktop app says so with `electronAPI.isStoreBuild` (absent otherwise and in the browser, where this is false).
 */
export const isStoreBuild = (): boolean => window.electronAPI?.isStoreBuild === true
