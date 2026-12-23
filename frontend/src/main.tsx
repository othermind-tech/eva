import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter } from 'react-router-dom'
import './fonts'
import App from './App.tsx'
import './index.css'
import { initAppearance } from '@/ui/appearance'

initAppearance()

// Development only (removed from production builds): handles for test scripts that need to put the app into a known state.
if (import.meta.env.DEV) {
  void Promise.all([import('@/store/chatStore'), import('@/store/sessionStore'), import('@/store/notificationStore')]).then(([c, s, n]) => {
    ;(window as unknown as { __evaStores?: unknown }).__evaStores = { chat: c.useChatStore, session: s.useSessionStore, notifications: n.useNotificationStore }
  })
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      staleTime: 30_000,
      refetchOnWindowFocus: false,
    },
  },
})

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>
)
