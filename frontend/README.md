# EVA Frontend

> **Location:** `frontend/` in the repository root
> **Last updated:** 2026-12-22
> **Stack:** Vite 7 + React 19 + TypeScript + Tailwind 4 + Radix UI + Zustand + TanStack Query v5 + Axios
> **Backend:** EVA FastAPI (port 8000) — `backend/`

---

## Quick Start

Requires **Node.js 22+** and **npm 10+** (declared in `package.json` `engines`; npm warns on older versions). Install with `npm ci` — it installs exactly what `package-lock.json` pins.

```bash
cd frontend
npm ci
npm run dev
```

Dev server runs at `http://localhost:5173`. All `/api` requests are proxied to `http://127.0.0.1:8000` (prefix stripped); set `EVA_BACKEND` in `frontend/.env.local` to use another backend.

---

## UI structure and conventions (read this first)

This is the **only** UI: build new screens the way this section describes. Sections further down that mention `NavRail`, `AppShell`, `WorkspacePanel`, `UserProfileModal` or the old colour names describe an earlier layout and are kept only where marked as still accurate.

### Where things live

| Folder | What it holds |
|---|---|
| `src/styles/tokens.css` | The design tokens: colours (dark and light), the accent, type scale, radii, spacing, density, text size. **The one source of truth for how things look.** |
| `src/ui/` | Shared components: `Button`, `IconButton`, `Input`, `Textarea`, `SearchBox`, `Switch`, `Segmented`, `Select`, `Combobox`, `SettingRow`, `Dialog`, `Popover`, `Menu`, `Badge`, `Chip`, `Tabs`, `Collapsible`, `EmptyState`, `ReasoningPicker`, and the alert model (`alerts/`). Import from `@/ui`. Styles: `ui.css` (generated from the approved wireframe, do not hand-edit the generated part; see its header) and `ui-real.css` (hand-written additions). All classes are prefixed `u-`. |
| `src/shell/` | The application frame: `AppFrame` (layout, session-wide hooks and dialogs), `Sidebar` (Chat / Projects, lists, account menu), `TopBar`, `RightPanel` (Alerts, Notifications, Activity; Preview shares the slot), `CapsNav` (Capabilities page frame), `useServerStatus` (health check and the locked backend card), `useAlertSources` (step limit, no credit). |
| `src/settings/` | The Settings window: `SettingsDialog`, `catalog.ts` (categories and the **search index**), `settingsStore` (open it with `useSettings.getState().openSettings('models')`), and one file per page in `pages/`. |
| `src/components/` | The older feature screens (Skills, Sub-agents, Daemons, Hooks, MCP, Memory, Knowledge base, Documentation, Projects, chat cards). They follow the tokens and the shared classes in `index.css`; new work in them should use `@/ui` components. |
| `src/api`, `src/store`, `src/hooks`, `src/lib`, `src/types` | Logic. |

### Rules for new UI

1. **Tokens only.** Colours are `var(--bg)`, `--surface-1/2/3`, `--border`, `--border-2`, `--text`, `--text-2`, `--text-3`, `--accent`, `--ok`, `--warn`, `--bad` (and `-bg` variants). No hex colours, no `rgba(...)` for brand tints (use `color-mix(in srgb, var(--accent) 14%, transparent)`).
2. **One type scale:** `--fs-xs` 12, `--fs-sm` 13, `--fs-md` 14, `--fs-lg` 16, `--fs-xl` 20, `--fs-display` 26. Nothing below 12px. Weights 400, 500, 600 only. Families: Inter for text, `var(--font-mono)` for code and ids. (Tailwind's `text-xs/sm/base/lg/xl` map to this scale.)
3. **Two radii:** controls `var(--r-ctl)` (8), surfaces `var(--r-surf)` (12); pills and dots may be fully round. No glows or coloured shadows; popovers use `var(--shadow-pop)`.
4. **Use the shared components** instead of raw `<button>` / `<input>` / hand-made overlays. Dialogs, menus and popovers come from `@/ui` (Radix), so keyboard use, focus and screen readers work.
5. **No new inline `style={{…}}` for look.** Use `u-` classes or Tailwind utilities; inline styles are for values that are computed at runtime.
6. **A setting row** is `<SettingRow rowId="…" title help scope control />` inside a `<Page>` of `src/settings/pages/`; add its entry to `settings/catalog.ts` so Settings search finds it. Group longer pages with `<Section>` (collapsible).
7. **An alert** (something that needs the user's attention) goes through the alert store (`useAlerts().raise({...})`): it shows as a card first, then stays in the Alerts tab until the cause is gone or the user decided. A navigation-only button must not use `resolves`. The backend-unreachable card is separate and locked.
8. **"API key needed"** (banner, card, error): open `openSettings('keys', { keyProvider })`, never a bare link to Settings.
9. **Wording:** sentence case ("Move to project…", "Log out", "Instructions for this chat"); no keyboard-shortcut hints (there are no shortcuts); "Library" is reserved for artifact libraries.
10. **Responsive:** below 900px the sidebar is a drawer and Settings is list-then-page; the right panel slides over below 1200px. Check every new screen at 1280, 820 and 600 wide.
12. **Alignment.** A control that sits alone on a full-width row (the run picker of the daemon monitor, the mode switch of the daemon form) uses `<Segmented fill …>`: the options share the width equally, text centred. Never leave a `Segmented` or a tab bar packed at the left of a wide box. Inside a `SettingRow` the control stays compact (no `fill`). After building a screen, look at it at full width and check that nothing is left-packed in a wide container; a quick test in the browser console: every `.u-seg` that is not `.u-fill` must be about as wide as its buttons.
11. **Security:** the CSP is `script-src 'self'`, `style-src 'self' 'unsafe-inline'`, no remote fonts or scripts. No inline `<script>`; anything that must run before first paint goes in `public/` (see `theme-boot.js`).

### Checking your work

- `npx tsc -b`, `npm run lint`, `npm run build`.
- A visual review page for the shared components is at `/ui-kit` (not linked from the app).
- In development only, `window.__evaStores` (chat, session, notifications) and `window.__evaSettings` let a console or test script put the app in a known state. They are removed from production builds.
- To point the dev proxy at another backend, put `EVA_BACKEND=http://127.0.0.1:PORT` in `frontend/.env.local` (not committed).


---

## Architecture Overview

> The `components/` part of this tree predates the current UI: `layout/AppShell`, `NavRail`, `WorkspacePanel`, `ChatTab`, `ProjectsTab`, `profile/UserProfileModal` and the other screens listed under them are gone. Their replacements are in `src/shell/`, `src/settings/` and `src/ui/` (see the section above). The `api/`, `store/` and `hooks/` parts are accurate.

```
src/
├── api/                    # One module per domain — all use Axios client
│   ├── client.ts           # Axios instance, JWT Bearer interceptor, 401 → refresh → retry
│   ├── auth.ts             # login, logout, refresh, sse-token
│   ├── chat.ts             # POST /chat
│   ├── conversations.ts    # CRUD, export (json/md/txt); rewind preview / rewind / undo / fork / summarize-from (TR-08)
│   ├── tools.ts            # tools, providersApi.list(), live models, costs
│   ├── secrets.ts          # API key upsert (write-only), Ollama base-url
│   ├── memory.ts           # user facts, agent scopes, grant-access
│   ├── rag.ts              # file upload, listing, ingest job polling
│   ├── executions.ts       # status (+DB fallback), running list, metrics
│   ├── agents.ts           # agent CRUD
│   ├── daemons.ts          # daemon CRUD, trigger, lifecycle, webhooks
│   ├── projects.ts         # project CRUD, artifacts, files, sub-resources
│   ├── skills.ts           # skill CRUD
│   ├── mcp.ts              # MCP server CRUD, sync, tools/resources/prompts
│   ├── prompts.ts          # POST /prompts/enhance
│   ├── hooks.ts            # tool hook configs
│   ├── events.ts           # GET /events/stream (daemon + execution SSE)
│   ├── attachments.ts      # file attachments on messages
│   ├── metrics.ts          # usage summary + time-range aggregate
│   ├── session.ts          # session config read/write (app startup hydration)
│   ├── wakeups.ts          # P-19: scheduled/background execution wakeups
│   └── health.ts
│
├── store/                  # Zustand stores
│   ├── authStore.ts        # JWT + refresh token, proactive 5-min-before-expiry refresh timer
│   ├── chatStore.ts        # Active conversation, SSE block state, viewMode routing, approval gate
│   ├── sessionStore.ts     # Provider/model/tools/hooks/flags — persisted to localStorage; plus transient `notices` (not persisted)
│   ├── uiStore.ts          # Transient UI state (panel open states, active tabs)
│   ├── notificationStore.ts# In-memory event log, unread count
│   ├── daemonWaitStore.ts  # Daemon runs that wait for the user's answer: tool, token, deadline (from the event feed)
│   └── updateStore.ts      # Electron auto-updater status (idle/downloading/ready)
│
├── hooks/
│   ├── useSSE.ts             # Fetch-based SSE reader (see SSE section below)
│   ├── useDaemonApprovals.ts # Daemon runs that wait for the user: the alert, the Review action, who waits (Q-15)
│   ├── useEventStream.ts     # Always-on daemon/execution event feed
│   ├── useCloseGuard.ts      # window surface for build/main.js to check before quitting
│   ├── useProjectSync.ts     # Polls project sync execution status
│   ├── useSessionAutoSave.ts # Single source of truth persisting sessionStore.config to backend
│   ├── useReasoningGuard.ts  # Keeps the reasoning level one the selected model offers; adds a notice when it changes it
│   ├── useMessageActions.ts  # Edit and retry of a user message, plus rewind, undo, fork, Summarize from here; used by ChatView and ProjectConvView
│   ├── useRewindPreview.ts   # GET …/rewind-preview as a never-cached query (the dialog, the edit box and Retry share it)
│   ├── useProviderBalance.ts # One shared query per provider for the account balance (1-minute cache); refreshes after a run
│   └── useUpdateEvents.ts    # Wires Electron updater events into updateStore/chatStore
│
├── components/
│   ├── layout/
│   │   ├── AppShell.tsx    # Root layout: NavRail + WorkspacePanel + ChatPage + side panels + UserProfileModal
│   │   │                   # Exports WorkspaceCtx + useOpenWorkspace() hook for descendants
│   │   ├── NavRail.tsx     # 56px left rail — EVA logo (welcome toggle), nav icons, avatar, bell
│   │   ├── WorkspacePanel.tsx  # Root: 360px left panel, Chat/Projects tab switcher + UserPill (~80 lines)
│   │   ├── FilterMenu.tsx      # Shared status/activity/sort filter dropdown — used by ChatTab + ProjectsTab
│   │   ├── ChatTab.tsx         # Conversations list — search, filter, date-grouped recents
│   │   ├── ProjectsTab.tsx     # Project tree — search, filter, expandable per-project child nav
│   │   ├── UserPill.tsx        # Bottom-of-panel user chip — opens UserProfileModal
│   │   └── TitleBar.tsx    # Custom frameless-window titlebar (Electron min/max/close)
│   │
│   ├── docs/
│   │   └── DocsPanel.tsx   # In-app documentation viewer (sidebar + article + on-page TOC)
│   │
│   ├── welcome/
│   │   ├── WelcomePanel.tsx    # Full-screen About EVA page — first login + logo click
│   │   └── WhatsNewModal.tsx   # Post-update changelog modal
│   │
│   ├── chat/
│   │   ├── ChatView.tsx        # Root state machine only (~330 lines) — scroll/pagination, SSE + execution-replay
│   │   │                       # wiring, send/edit/retry, routes viewMode to the feature-folder panels below
│   │   ├── ChatViewModes.ts    # Shared PANEL_VIEW_MODES set + isPanelViewMode() — used by ChatView's 3 view-mode checks
│   │   ├── ProjectConvView.tsx # Project-scoped conversation viewport — reads the same chatStore.messages/
│   │   │                       # activeConversationId slot as the main view, not an independent copy. Edit and
│   │   │                       # retry work here too (shared `useMessageActions` hook)
│   │   ├── ChatHeader.tsx      # Conversation title, model badge, execution status
│   │   ├── MessageList.tsx     # Message thread, one MessageItem per turn — NOT virtualized (the approach is still
│   │   │                       # undecided). A `summary` marker is its own item (SummaryRow)
│   │   ├── MessageItem.tsx     # Renders all block types; parses [SENSITIVE:] placeholders; the ⋯ menu on user messages
│   │   ├── MessageMenu.tsx     # ⋯ menu on a user message: Rewind / Fork / Summarize from here (drawn in a portal)
│   │   ├── RewindDialog.tsx    # The rewind dialog: three modes, what goes back, conflicts, what cannot be undone, memory facts (TR-08)
│   │   ├── MessageActionsLayer.tsx # Above the message box: the dialog, the Undo bar and the notes for rewind / fork / summarize
│   │   ├── UndoChangesChoice.tsx # Edit and Retry: "also undo the changes EVA made" (only when the removed turns made some)
│   │   ├── SummaryRow.tsx      # "Summary from here" marker (collapsed): where a summary starts and what it says
│   │   ├── MessageInput.tsx    # Textarea, send, attach, modes toggle
│   │   ├── ToolCallCard.tsx    # Inline tool call line: name + a short argument hint, spinner → done / failed / not run;
│   │   │                       # arguments and result when opened
│   │   ├── ReasoningBlock.tsx  # Collapsible reasoning (chain-of-thought) block
│   │   ├── SubagentActivityCard.tsx # Subagent delegation block
│   │   ├── SensitiveMemoryCard.tsx  # Inline grant-access UI for [SENSITIVE:] placeholders
│   │   ├── ExecutionBadge.tsx  # Execution ID chip
│   │   ├── ExecutionStatusBar.tsx   # Live execution step progress
│   │   ├── ModesButton.tsx     # Quick-access agent/skill/approval mode toggles
│   │   ├── SessionNotices.tsx  # Amber notice at the top of the chat area: session settings changed for the user
│   │   ├── BalanceBanner.tsx   # Red banner when the provider reports no usable credit (usable === false)
│   │   ├── EmptyState.tsx      # New conversation landing with suggestion chips
│   │   ├── CoordinatorPhaseCard.tsx # Multi-agent coordinator phase/result display
│   │   ├── PlanTraceCard.tsx   # Plan-mode step trace (pending/running/done/skipped)
│   │   └── InlineDisclosure.tsx # Shared collapsible summary/detail primitive
│   │
│   ├── agents/              # Subagent browse/list/edit views — viewMode 'agent'/'agents'
│   │   ├── AgentBrowseCard.tsx    # Browse-idle state (no agent selected)
│   │   ├── AgentProfileCard.tsx   # Selected-agent idle state (no messages yet)
│   │   ├── AgentsMainView.tsx     # 2-level router: list vs. edit form
│   │   ├── AgentListCard.tsx      # Single agent row — also reused by projects/ProjectAgentsTab
│   │   ├── AgentsListView.tsx     # Full list with default/custom filter
│   │   └── AgentEditView.tsx      # Create/edit form (~770 lines)
│   │
│   ├── daemons/              # Daemon browse/list/edit views — viewMode 'daemon'/'daemons'
│   │   ├── DaemonBrowseCard.tsx   # Browse-idle state
│   │   ├── DaemonMonitorCard.tsx  # What the Monitor button opens: does a run wait for the user, and how the latest run ended
│   │   ├── DeleteDaemonDialog.tsx # "Delete <daemon>?": the history goes too, cannot be undone; Pause instead
│   │   ├── DaemonRunDetail.tsx    # One run, step by step (GET /daemons/{name}/runs/last), with the picker: latest / last completed / failed / cancelled
│   │   ├── daemonRuns.ts          # The words for a cancelled run, and for the steps of a run (tool arguments, approvals)
│   │   ├── DaemonLifecycleBadge.tsx
│   │   ├── DaemonWebhookSection.tsx
│   │   ├── DaemonRunHistoryTab.tsx
│   │   ├── DaemonListCard.tsx     # Single daemon row — also reused by projects/ProjectDaemonsTab
│   │   ├── DaemonsListView.tsx
│   │   ├── DaemonsMainView.tsx    # 2-level router: list vs. edit form
│   │   ├── DaemonEditView.tsx     # Create/edit form (~880 lines — largest component in the app;
│   │   │                          # also defines the colocated DaemonToggle helper)
│   │   └── daemonFormat.ts        # formatInterval/formatRelativeTime/formatDurationMs/daemonRunStatusConfig
│   │
│   ├── skills/               # Skill browse/edit views — viewMode 'skills'
│   │   ├── SkillsMainView.tsx     # 3-level router: list / folder / file editor
│   │   ├── SkillsListView.tsx
│   │   ├── SkillCreateForm.tsx
│   │   ├── SkillFileTreeNode.tsx  # Recursive file tree (self-referencing)
│   │   ├── SkillFolderView.tsx
│   │   ├── SkillFileEditor.tsx
│   │   └── skillHelpers.tsx       # fileIcon, setFrontmatterTools
│   │
│   ├── projects/             # Project workspace — viewMode 'projects'
│   │   ├── ProjectCreateView.tsx
│   │   ├── ProjectsBrowseCard.tsx # Root router: create form / no-selection card / overview+tabs
│   │   ├── ProjectOverviewBody.tsx
│   │   ├── ProjectArtifactTab.tsx # Tasks/Errors/Policies raw-.eva-file viewer (asks for `<type>.eva`); the journal goes to JournalView
│   │   ├── JournalView.tsx # The project's Journal tab: one card per run, what the project memory added / removed (S-17)
│   │   ├── PolicyProposalsBanner.tsx # Changes to the project's rules that wait for the user (S-17); approve / reject
│   │   ├── ProjectAgentsTab.tsx
│   │   ├── ProjectDaemonsTab.tsx
│   │   ├── ProjectMCPTab.tsx
│   │   ├── ProjectConvList.tsx
│   │   ├── ProjectKnowledgeTab.tsx
│   │   ├── ProjectFilesTab.tsx
│   │   ├── DonutChart.tsx         # DonutTip / DonutChart / ConcentricDonut — cost/token/execution rings
│   │   ├── ExecutionFooter.tsx    # Metrics summary shown below a completed execution
│   │   └── projectFormat.ts       # Formatters + file-tree helpers (buildTree, FileTreeNode, FileIcon, ...)
│   │
│   ├── memory/               # viewMode 'memory'
│   │   ├── MemoryBrowseCard.tsx   # Top-level router
│   │   ├── UserFactsView.tsx
│   │   └── AgentMemoryView.tsx
│   │
│   ├── rag/                  # viewMode 'rag'
│   │   └── RAGBrowseCard.tsx      # Knowledge-base browse/upload/delete
│   │
│   ├── profile/              # UserProfileModal cluster — rendered at AppShell root, not inside WorkspacePanel
│   │   ├── UserProfileModal.tsx      # Named export, imported directly by AppShell.tsx
│   │   ├── ProvidersTabContent.tsx
│   │   ├── ProviderBalance.tsx       # CardBalance (line on a provider card) + BalanceDetail (breakdown, refresh, errors, spent estimate)
│   │   ├── AccountTabContent.tsx
│   │   ├── ChangePasswordModal.tsx
│   │   ├── LanguageCombobox.tsx
│   │   ├── PrefFallbackRow.tsx
│   │   ├── PrefFallbackChainEditor.tsx
│   │   └── profileConstants.ts       # TZ_LIST, LANGUAGE_LIST, PROFILE_INPUT, profileFocus/profileBlur
│   │
│   ├── panels/
│   │   ├── SessionPanel.tsx    # Provider, model, tools, agent mode, skill mode, hooks, project-rules approval — auto-save
│   │   ├── ProtectedPathsEditor.tsx # "Protected files": the user's own list + the read-only built-in list (S-13)
│   │   ├── RewindSettings.tsx  # "Rewind": the standing answer for memory facts learned in removed messages (ask / delete / keep)
│   │   ├── MCPPanel.tsx        # MCP server list (cloud-scoped), edit form, ServerDetail expand
│   │   ├── AnalyticsPanel.tsx  # Token usage, cost breakdown, provider charts
│   │   └── HooksPanel.tsx      # Tool hook configuration
│   │
│   ├── approval/
│   │   └── ApprovalGate.tsx    # Tool / project-rules / protected-file approval + plan approval modal overlay
│   │
│   ├── notifications/
│   │   ├── NotificationDrawer.tsx  # Daemon + execution event feed
│   │   └── ActivityTab.tsx     # Persistent "what's running/paused now" view (wakeups + running executions)
│   │
│   ├── common/
│   │   ├── ProviderRequiredModal.tsx # Shown when sending/enhancing without a configured provider
│   │   ├── StepLimitBanner.tsx # Inline banner + extend-limit action when a run hits max steps
│   │   └── WorkerDownBanner.tsx # Backend worker-unreachable banner
│   │
│   └── ui/
│       ├── SearchableSelect.tsx
│       ├── SystemPromptField.tsx
│       ├── ReasoningControl.tsx # Reasoning-effort level selector (provider-capability-aware)
│       ├── BalanceChip.tsx      # Short account balance beside the model chip in the chat header
│       └── ErrorBoundary.tsx
│
├── pages/
│   ├── AuthPage.tsx        # Login + signup, animated EVA card
│   └── ChatPage.tsx        # Authenticated root
│
├── lib/
│   ├── constants.ts        # SSE_ENDPOINT, SSE_TIMEOUT_MS, etc.
│   ├── utils.ts            # cn(), date helpers
│   ├── memoryCategories.ts
│   ├── ragFileTypes.ts
│   ├── reasoning.ts        # snapReasoningLevel(): the closest level a model offers (mirrors the backend's rule)
│   ├── balance.ts          # describeBalance(): turns a balance answer into text; error kinds; spentInEva() estimate
│   ├── daemonApproval.ts   # Reads a daemon run's pending question from its stream (GET /eva_response?conversation_id=<daemon id>)
│   ├── serverTime.ts       # A server time with no zone is UTC (a run that just started is not hours old)
│   ├── approval.ts         # approval prompt helpers: scope (tool / policy / path / risk), the arguments as fields (argFields), the policy change, the protected path
│   ├── rewind.ts           # rewind wording (the three mode names), error-code texts, result line, small rules the dialog shares
│   ├── journal.ts          # parseJournal(): a `journal.eva` line -> entry (time, turn, sentence, per-file changes, policy note)
│   └── docsIndex.ts        # DocPage/DocSection types + useDocsIndex() — fetches /docs/manifest.json (no hardcoded nav tree)
│
├── types/
│   └── api.ts              # All TypeScript interfaces matching backend Pydantic models
│
public/
├── eva-icon.svg            # Cat-in-gradient-circle icon (transparent) — NavRail, EmptyState, SVG favicon
├── eva-main.svg            # Cat + EVA wordmark with underline (transparent) — WelcomePanel hero
├── eva-main-no-underline.svg  # Same without the underline, more compact — AuthPage login card
├── favicon-32.png          # 32 px PNG favicon fallback (generated from the icon artwork)
├── apple-touch-icon.png    # 180 px opaque PNG for iOS home-screen icons
└── docs/                   # Static markdown files served by Vite (31 files across 16 sections)
    ├── 01-introduction/
    ├── 02-conversations/
    ├── 03-tools/
    └── … (16 sections total)
```

---

## viewMode Routing (chatStore)

> In the current UI, `'settings'` now shows the **Tools** manager inside Capabilities (session settings moved to the Settings window, which is not a view mode), and `'analytics'` is no longer reachable from the UI (Usage and cost is a Settings page). The other view modes are unchanged.

`ChatView.tsx` uses a `viewMode` field in `chatStore` to render different content in the main area without a URL-based router. This keeps navigation state in-memory and avoids page reloads.

| viewMode | What renders |
|----------|-------------|
| `'conversation'` | Active conversation thread |
| `'agents'` | Agent list + create/edit form |
| `'daemons'` | Daemon list + create/edit/trigger |
| `'skills'` | Skills list |
| `'mcp'` | Global MCP server list |
| `'mcp_edit'` | MCP server edit form (mcpBrowseId) |
| `'projects'` | Project browse/detail (`projectBrowseId`) — `'__new__'` = full-page create form, else a real id = project overview/detail |
| `'memory'` | Memory panel |
| `'rag'` | Knowledge base panel |
| `'hooks'` | Tool hooks panel |
| `'analytics'` | Analytics/cost dashboard |
| `'docs'` | In-app documentation viewer (DocsPanel) |
| `'welcome'` | About EVA full-screen page (WelcomePanel) |

`chatStore` companion fields for `'docs'`: `docsPath: string` — the current page ID (e.g. `'01-introduction/01-getting-started'`). Action: `setViewDocs(path?)` — resets conversation state and enters docs mode.

`'welcome'` action: `setViewWelcome()` — resets via `VIEW_RESET` and enters welcome mode. Triggered automatically on first login (checked via `localStorage` key `eva_welcome_seen_<username>`), and toggled by clicking the EVA logo in the NavRail.

Navigation actions (`setViewMCP`, `setViewMCPEdit`, `setViewProject`, etc.) are dispatched from anywhere and always update `viewMode` + a companion ID field in the store.

---

## State Management

| Store | Persisted | Contents |
|-------|-----------|----------|
| `authStore` | `localStorage` | JWT, refresh token, username, expiry, refresh timer |
| `sessionStore` | `localStorage` (`eva-session`) | Provider, model, tools, mode flags — `isDirty` excluded |
| `chatStore` | No | Active conversation, SSE block state, viewMode, approval gate, mcpReturnProjectId |
| `uiStore` | No | Panel open states, active tabs |
| `notificationStore` | No | Last 50 daemon/execution events, unread count |

**Auto-save:** `SessionPanel` debounces 800ms then calls `POST /set-session`. No manual Save button. Transient "Auto-saving… / Saved" chip in panel header.

---

## Auth Flow

1. `POST /auth/login` (form-encoded — `application/x-www-form-urlencoded`) → `{access_token, refresh_token, expires_in: 86400}`
2. Access token stored in `authStore`; proactive refresh scheduled 5 min before expiry via `setTimeout`
3. Axios interceptor catches 401 → queues in-flight requests → `POST /auth/refresh` → retries queue
4. SSE: `POST /auth/sse-token` → 30s single-use UUID → passed as `?sse_token=` on the stream URL

---

## SSE Architecture (fetch-based)

The chat stream uses `fetch()`, **not** native `EventSource`. This was necessary because:
- `EventSource` cannot set an `Authorization` header
- `EventSource` gives no access to HTTP status codes on failure

Flow (`useSSE.ts`):
1. `POST /auth/sse-token` → single-use UUID (30s TTL)
2. `fetch GET /eva_response?conversation_id=…&sse_token=…` with `Authorization: Bearer <token>`
3. Stream body read line-by-line; SSE `event:` / `data:` lines parsed manually
4. Only opens when **both** `conversationId` AND `executionId` are set (prevents re-opening on history load)

### SSE Field Name Normalisation

The backend sends non-standard field names on some events. `useSSE.ts` normalises before dispatch:

| Event type | Backend field | Frontend field |
|------------|--------------|----------------|
| `tool_call` | `call_id` | `tool_call_id` |
| `tool_call` | `arguments` | `tool_input` |
| `tool_result` | `call_id` | `tool_call_id` |

### Tool Call Card lifecycle

1. `tool_call` event → `addToolCall()` → card appears with spinner
2. `tool_result` event → `resolveToolCall()` → spinner → green tick (or red X if `is_error: true`)
3. `done` / stream end / stop → `finalizeMessage()` closes any still-pending block with `result: null`. A call closed that way never ran (stopped, cancelled, a rejected approval), so the card reads **not run**, never "done". A real result is always an object or a string.
4. After a reload the same blocks are rebuilt from the message list (next section).

The closed card is one line: the tool name, a short hint of what it was given (the `path`, `command`, `query` or `url` argument, else the first string argument), and its state. Opened, it shows the arguments, then the result.

## Conversation history (TR-07)

The conversation record is the only transcript. `GET /conversations/{id}/messages` returns one row per message, oldest first, and `apiMessagesToUI(rows)` in `chatStore.ts` turns the rows into the **same shape the live stream builds**: a whole turn of assistant rows becomes ONE assistant message whose blocks run in the order things happened, so a reload reads like the live view did.

| Row | On reload |
|---|---|
| `user` | A user message (ends the previous assistant turn) |
| `tool_call` | The narration (`content`, first row of a round only) as a text block, then a tool card. `reasoning` comes first on its row, as a collapsed `Reasoning` block. A round with several calls is one row per call, ids `{id}`, `{id}#1`, … (opaque) |
| `tool_result` | Paired with its call by `tool_call_id`; rows from before that id existed pair by position, and the name falls back to the result's |
| `text` (assistant) | A text block, with its reasoning first |
| `plan` | The `Completed plan · n/m steps` block at the TOP of the turn, as live. Counts come from `detail` (`steps_failed`, `steps_skipped`, `replans`); a step with `replaced: true` reads "replaced", neutral, and does not turn a completed plan red |
| `approval` | A quiet one-line note (`Approved: write_file`, `Plan rejected: <reason>`, `Allowed more steps`); amber when denied, rejected or timed out |
| `error` | The usual error block, marked `historic` so it has no Retry |
| any other `type` | Its `content` as a quiet note, so a later row type never breaks or hides a turn |

- **Pages.** A long tool round can run across the page boundary. Results that arrive ahead of their call are held as `orphanResults`, and `prependMessages` joins the two halves with `mergeAssistantMessages`. The older page's last message and the loaded page's first message are one turn when both are assistant messages.
- **Edit and retry** (`hooks/useMessageActions.ts`, shared by the chat and the project conversation view). A message you just sent has only a local id until `POST /chat` returns `user_message_id`; the frontend then swaps it in (`setMessageId`), so the cut (`DELETE .../messages?from_message_id=`) hits the right turn. A cut that deletes nothing means the server did not know the id, usually because the send never reached it; the conversation is then reloaded from the server and the message is sent again. In a project the hook keeps the view in the project (`setActiveConvInPlace`, reload without leaving).
- **A conversation from before the record** answered `POST /chat` with a 409 ("created before the conversation record existed"). `isLegacyConversationError` (matched on that text, because the status is shared with "a response is already in progress") shows "This conversation can be read but not continued" with a **Start a new conversation** button and no Retry. The backend now converts old conversations, so this stays as a fallback.
- **What differs from the live view, on purpose.** Reasoning is collapsed (live shows it open while streaming); approval decisions appear as notes (live handles them in a dialog); the plan line sits at the top, where live puts it. A cancelled run is cut from the record, so a reload shows only the user's message, plus a `Denied: <tool>` note when the cancel was a refused approval.

## Approvals, project rules and protected files (S-17, S-13, S-12)

The `approval_required` event has a `scope`, and one card (`ToolApprovalCard` in `ApprovalGate.tsx`, helpers in `lib/approval.ts`) answers all four with the same `POST /executions/{id}/approve|reject`:

| `scope` | Asks about | Card |
|---|---|---|
| `tool` (also when absent) | a tool call | "Allow EVA to run this command?", a card in the conversation (see below) |
| `policy` | a change to the project's `policies.eva` (tool `project_artifact_write`) | "Project Rules Change": the added or replaced rule as text (`append` / `replace_section` show `content`, `edit` shows the old and new text). Rejecting stops the run; with `per_conversation` the card says one approval covers the conversation |
| `path` | a protected file or folder (the file tool) | Red "Protected File": the path and the backend's `note` (which pattern matched, built-in or user list). An approval covers that path for the rest of the conversation, a different path asks again, a rejection cancels the run |
| `risk` | a call the risk gate judged risky (S-12), whatever `tool_approval_mode` says | Amber "Risky action": the backend's `note` first, in a warning box, shown as it comes (it starts with the level, "Risk: high. …"; **never parsed**), then the tool and its arguments. **Approve means this one call only**: the card offers no "for the rest of the conversation" and says it will ask again. Rejecting stops the run |

- **A tool call's approval is a card in the conversation** (2026-12-07): `useSSE` sets `approval` with `inline: true`, `InlineToolApproval` (rendered at the end of `MessageList`) shows `ToolApprovalCard` in its `inline` variant (the command as `$ …`, the arguments, the time limit, Deny / Allow once with Ctrl+Enter), and `AppFrame` leaves out the dialog for it. The other approvals stay dialogs. **`purpose`** (on `approval_required`, `execution.awaiting_approval` and the running row) is what the call is for in the model's words, shown as one line under the header, above the command; it is the model's claim, never checked, so the command stays the thing approved. The `description` argument that carried it is not listed again. A shell command the safety check refuses never reaches the card: it comes back as a tool result with `blocked: true` and `refused_before_approval: true`. A question set is asked once per run: asking it again gives the model the earlier result, with no second `question_required`.
- **The plan approval** has its own layout in the theme's colours and fonts: "Click any text to change it." (the goal, each step's title and description, with an underline on hover), + Add step, a trash per step. **Reject is split**: Reject (no reason: the run is cancelled) and Ask for changes (a reason: the backend revises the plan, up to its round limit).
- **The arguments** (`argFields` in `lib/approval.ts`, `ArgList` in the card). `args_preview` is JSON, so a file's content or a script has its line breaks as `\n`; each argument is shown as a field with the line breaks restored: short values on a line, long or multi-line values (a file's content, `script_save`'s whole script) in a scrollable monospace box (`u-argblock`). The arguments are **open by default** when any value is long, because that value is the thing being approved. A value the backend cut ends in `…<truncated, N characters in all>`: the marker is removed and the card says "Only the first X of N characters are shown here." Keys that hold secrets arrive as `<redacted>` and are shown as that. The `script_save` card adds "This script will run on its own, with no model checking it, each time a daemon uses it. Read all of it before you approve."

- **Settings** (Session Settings page). "Changes to project rules" is `policy_approval_mode` (`always_ask` default, `per_conversation`, `auto`), saved through the normal autosave. "Protected files" is `protected_paths`: a textarea with one gitignore-like pattern per line, saved with `PATCH /session/permissions` so a 422 message (bad pattern, over 300 characters, more than 200 lines) is shown as the server wrote it; the built-in list (`protected_paths_defaults`) is shown read-only. After a save the store's copy is updated without marking the config dirty, because the autosave sends the whole config.
- **Proposals.** The post-turn project memory and daemons cannot wait for an answer, so their change to `policies.eva` is saved as a proposal. `PolicyProposalsBanner` (on the project page, above the tabs) lists the pending ones with who proposed it and the expiry date (7 days; an expired one is never applied), with Approve / Reject. One query `['policy-proposals', projectId]` (all statuses, refreshed every minute) feeds the banner and the "Earlier changes" list; a decision invalidates it and `['project-artifact', projectId]` so the Policies tab shows the new text. 404 / 409 / 410 get their own wording; a `failed` answer means the text to replace was gone and nothing changed. A project that never had a proposal shows nothing.
- `search_files` / `find_files` leave protected files out and report `skipped_protected`; the tool card says "N protected files were left out of this result".
- **The project journal** (S-17). After every run the backend's artifact updater appends one line to `journal.eva`. The **Journal** entry under a project in the sidebar opens it as `JournalView`: one card per run, newest first, with the time, the turn and the sentence, then per file `+added / −removed` and the lines themselves (added in green, removed struck through), "…and N more lines not listed" for the ones the backend left out, and a note when the backend cut the list at its 1200-character limit. A run that proposed changes to the project's rules says so; "N still waiting for your approval" is added only to the newest such entry and only while the live proposals list (the same query as the banner) still has pending ones, so an old entry never claims something is waiting that was decided since. The latest 20 entries are shown, with "Show all N entries", and a "Raw text" toggle shows the file as it is. `lib/journal.ts` does the parsing; a line it does not recognise is kept as a plain line, never dropped. The project does not ask before writing to `tasks.eva` / `knowledge.eva` / `errors.eva`; this view is where the user sees what was written.

---

## Daemon runs that wait for the user's answer (Q-15)

A daemon run in `always_ask` stops at a tool call and waits up to an hour for approve or reject. A daemon has no chat window, so before this the prompt never reached the user and the run was cancelled when the wait ran out. Now:

| Where | What the user sees |
|---|---|
| **Alert** (`useDaemonApprovalAlerts`, mounted in `AppFrame`) | "<daemon> is waiting for your approval." in the Alerts tab (group "Needs your decision"), with the tool and the time the wait ends, and **Review**. It clears when the wait is over |
| **Activity tab** | The row reads "Daemon · <name>", "Waiting for your approval to use <tool>" and has **Review** |
| **Daemon card** | A line under the header ("Waiting for your approval to use <tool>", **Review**) |
| **Monitor** (the Monitor button of a daemon, `DaemonMonitorCard`) | A badge "Waiting for approval" and the same notice with **Review**; below it the latest run (status, how it ended, tokens) |
| **Notifications** | "Waiting for your approval" (opens the question) and "Daemon cancelled" (a rejected tool, no answer in time, or cancelled by the user: amber, never red) |
| **The card** | The usual approval card; the subtitle names the daemon ("The daemon \"x\" wants to call a tool"). Approve or Reject answers the daemon's own run (`event.execution_id`); an answer to a wait that already ended says so and closes |

- **Who waits** is decided by `GET /executions/running` (`status: "awaiting_approval"`, `daemon_name`; for a daemon row `conversation_id` is the daemon's own id). The events (`execution.awaiting_approval` / `approval_resolved`) only make it arrive at once: they refresh that list and add the details only the event has (tool, token, deadline) to `daemonWaitStore`. The running list's row also carries the open question while a run waits (`approval_token`, `tool_name`, `scope`, `expires_at`), so an app opened while a run already waits shows the same alert, with the tool and the deadline, and no event is needed (`waitDetails` in `useDaemonApprovals.ts` prefers the row).
- **Review** (`useReviewApproval`) reads the question from the daemon's stream, `GET /eva_response?conversation_id=<daemon id>`, which replays the run's buffer to a late subscriber (`lib/daemonApproval.ts`). With the token (from the row, or the event) it takes the matching chunk at once (about 0.3s); without one (an older backend) it takes the last chunk after a moment of quiet (about 1.3s). The chunks are never removed, so an answered question is still in the buffer: that is why the running list, not the stream, says whether a run waits. The card opens through `chatStore.setApproval`, so it shows over whatever screen is open. If another question is already open the user is asked to answer it first.
- **A wait that ends while its card is open** (the hour ran out, or the run was cancelled) closes the card and shows a short note ("That request ran out of time" / "That run was cancelled"), from `execution.approval_resolved`.
- **A cancelled run is not a failure** (`daemonRuns.ts`): the run history shows a "Cancelled" badge, a chip for the reason and the sentence the backend wrote ("Cancelled: you rejected 'write_file'.") in the warning tone. The daemon's failure count is unchanged and nothing is retried.
- **Only daemon runs** are handled here; a chat shows its own question in the chat.

---

## One run of a daemon, step by step (the Monitor)

The Monitor button of a daemon opens `DaemonMonitorCard`: the "waiting for your approval" notice (above) and `DaemonRunDetail`, which reads `GET /daemons/{name}/runs/last?outcome=any|completed|failed|cancelled`. The backend keeps only the **last 50 runs** of a daemon (rows and records) and answers **one run per call**, so the picker ("Latest", "Last completed", "Last failed", "Last cancelled") asks for each; "why did it fail at 09:00?" is answered by "Last failed" even if later runs succeeded, within those 50. A 404 is not an error: "No failed run among the last 50 runs of this daemon." (and "No runs recorded yet" when there is no run at all).

- **The summary**: a status badge (Completed / Failed / Cancelled / Running), a "Script" badge for a script daemon, the reason chip (`termination_reason`: for a cancelled run the words of `daemonRuns.ts`, for a failed run the code, e.g. `AgentError`), the time and duration, the backend's sentence (`error_message`; a cancelled run's in the warning tone, a failed run's in red), the run id, and the model and token count (absent for a script daemon).
- **The steps** (`steps`, flat and in order): `trigger` ("Started by" and what started it), `model` (what the model said, the tools it called as `→ tool(args)`, the model and tokens), `tool` (an expandable line: tool, ok / failed / unknown mark and the arguments in brief; open it for the full arguments and the result), `note` (a script daemon's result: exit code and what the script printed), `error`, `approval` ("Asked for approval to use …", "You approved / rejected …", "Nobody answered in time …"). A type this version does not know is shown if it has text. A tool call that was refused (a protected path, a risky call in an unattended run) is an ordinary failed tool step with the backend's text, or "(output left out: …)" when the file was secret-like.
- **Limits shown to the user**: `record_available: false` says the detail is no longer kept; `truncated` says "Only the first N of M steps are shown. Long texts are cut."; a `running` run says "In progress: the steps so far" and is polled every 4 s.
- **Fresh without a reload**: any `daemon.*` event, and the approval events, invalidate `['daemon-run-last', name]` (and the run history), so the card follows a run that starts, waits, ends or is cancelled while it is open. The picker belongs to one daemon (`key={name}`): opening another daemon starts again at the latest run.

---

## Deleting a daemon

`DELETE /daemons/{name}` now removes the daemon **and the record of its runs** (the cost of those runs stays in the usage totals). The three delete buttons (the daemon list, a project's daemons, the daemon's own page) open `DeleteDaemonDialog` instead of a one-line confirm:

- It says in plain words that the settings and the record of past runs will be removed, that this cannot be undone, and that the cost stays in the usage totals.
- **Pause instead** (`POST /daemons/{name}/pause`; it keeps the history and a run in progress finishes; Resume undoes it) is offered unless the daemon is already paused; for a paused daemon the dialog says it is not running and only offers Delete. After a pause the card shows Paused and the dialog closes.
- A failed pause shows its message in the dialog; a failed delete keeps its existing message on the page. The backend's `keep_runs` option was not asked for: a daemon deleted for good leaves nothing behind.

---

## Risk guard and second opinion (S-12, S-18)

Two settings on *Settings → Permissions and safety*, both saved with `PATCH /session/permissions` (not the session autosave; `POST /set-session` leaves them alone). Code: `src/settings/RiskSettings.tsx`.

- **Ask before risky actions** (`RiskGuardRow`, `risk_guard`): *High risk only* (default) / *Medium and high* / *Never*. The help says what the rules look at, that a risky call in a daemon run is refused (nobody can be asked), and that it is a safety net, not a guarantee. *Never* adds a warning box.
- **Advanced: second opinion on risk** (`DecisionAnalyzerForm`, `decision_analyzer`): a section that is **collapsed by default**. *Off* / *A model* (provider and model pickers) / *A decision service* (address, write-only token). Also *Which calls* (`scope`: medium-risk or every changing call), *Wait at most* (`timeout_seconds`, 1 to 60, checked before sending), *Send my request too* (`share_task`). A box says what is sent. The call contract is in a collapsed "How a decision service is called".
- **Nothing is applied until Save.** Save sends the whole analyzer; *Off* + Save sends `{kind: "none"}`. The token is only sent when typed (`decision_analyzer_token`); the page learns only `token_set` ("Token saved" badge). **Remove token** sends `""`. The token is never shown back.
- **Errors.** A 422 (for example an `http://` address that is not on this computer) is shown as the server wrote it. A 424 `provider_not_configured` (no model chosen yet, which the server requires before any permission change) is replaced by "Choose a model first (Settings, Models and providers), then change this setting." because the server's text mentions `POST /set-session`.
- The analyzer can only make a call riskier; its failure or timeout is ignored (said in the help). Search rows: `risk-guard`, `decision-analyzer` (`settings/catalog.ts`).

---

## Deleting a conversation and the file library (DB-05)

A file added to a chat goes into the user's file library; a conversation only links to it. Deleting a conversation used to leave its files behind.

- **The delete flow** (`components/chat/DeleteConversation.tsx`, hook `useDeleteConversation`, used by `ChatActions` in the sidebar and top bar, and by a project's conversation list). It first asks `GET /conversations/{id}/delete-preview`:
  - nothing that only this conversation uses (`removable_count: 0`): deletes at once, as before, no dialog;
  - the standing choice is `delete` or `keep`: deletes with **no body**, the server applies the choice;
  - `ask` with files: the dialog. It lists the files only this conversation uses (name, type, size) **unticked**, "Select all / none", and the files another conversation also uses greyed under "Kept" ("also used by N other conversations"). The button reads "Delete" or "Delete and remove N files". The body sent is `{delete_attachment_ids}`; **an empty list means keep every file**.
  - **Always do this** (a checkbox shown only when none or all are ticked): after a successful delete, `PATCH /session/permissions {attachment_delete_choice}`; if that fails, an alert says the conversation was deleted but the choice was not saved.
  - A failed preview opens the dialog with the error, **Try again**, and a Delete that keeps every file. If fewer files were removed than chosen, an alert says so.
  - "Delete all conversations" (`GET /conversations/all/delete-preview`, `DELETE /conversations`) has API functions (`conversationsApi.deleteAllPreview`, `deleteAll`) but **no screen**: the new UI has no such button.
- **The setting** (`settings/DeleteFilesRow.tsx`, Settings, Permissions and safety): "When I delete a conversation": Ask me / Delete its files / Keep its files (`attachment_delete_choice`). Saved with `PATCH /session/permissions`; the "choose a model first" 424 gets the same plain text as the risk settings.
- **The file library** (`components/library/FileLibrary.tsx`, account menu, **File library**, view mode `library`): `GET /attachments` with `linked_conversations`: name, size, date (server times read as UTC), "Used in N conversations" or "Not used", a delete button per file (a warning box when N > 0: the text already in those conversations stays, an image is no longer shown on later turns) and **Delete unused files** (one `DELETE /attachments/{id}` per file; a partial failure says how many failed). The menu item sits between Capabilities and Documentation; when the Storage and cleanup page is built, the library may move into it.

---

## Script-mode daemons and the Scripts screen (P-05a)

A daemon can run a saved script (Python, PowerShell, batch or bash) instead of asking a model: no provider, key or tokens.

- **The mode switch** (`components/daemons/DaemonScriptSection.tsx`, in `DaemonEditView`, section "What it does"): *Ask a model* / *Run a saved script*. In script mode the Behaviour (prompt, trigger message), Model and Tool whitelist sections are hidden; schedule, retries, events, webhook, project and the run history stay. A script picker lists `GET /daemon-scripts` (size, description, "Run by", the server's advisory `warning`); with no scripts it says to ask EVA in a chat. Validation: the script is required.
- **Saving.** `execution_mode` is sent on **every** save (the request is a full replace: leaving it out puts a script daemon back to `agent`); `script_name` only in script mode; the prompt, trigger, model, provider, tools and `max_steps` are not sent in script mode (`system_prompt` is optional in `DaemonConfigRequest`). A 422 with a plain `detail` (the script is not saved, or its file no longer matches what was saved) is shown under the script picker as the server wrote it.
- **Daemon list and page.** A card shows a "Script: name" badge; the page header says "runs a saved script" instead of "max N steps". The run detail already shows a script run's `note` step (exit code, stdout, stderr) and `ScriptFailed` and similar reasons with the server's sentence. The "Last run" and "Failed at" times of the daemon page now read the server's zone-less times as UTC (`lib/serverTime.ts`).
- **The Scripts screen** (`components/daemons/ScriptsView.tsx`, Capabilities, **Scripts**, view mode `scripts`): list with size, saved time, description and "Run by N daemons" or "Not used"; a row opens the script's text in a scrollable monospace block (`GET /daemon-scripts/{name}/content`); delete with a confirm. A script a daemon runs cannot be deleted: the dialog names the daemons and disables Delete (the 409 itself is shown if it still comes).
- **The monitor's trigger box** (`MessageInput`, daemon view): "Add context for this trigger" sends `context_message` with `POST /daemons/{name}/trigger`; the server adds it to the configured task for that one run (not saved) and answers `context_used: true`, which shows "Your context was added to this run.". For a **script daemon** the box is disabled ("This daemon runs a saved script, so there is no context to add.") and nothing is sent; triggering it also needs no chat model (an agent daemon still asks for one). A 422 shows the server's sentence.
- **Not built, on purpose:** uploading and replacing a script. This was left out until it is settled (the agent saves scripts with `script_save`, and the user approves the whole script in the approval card, which already shows long values).

---

## Storage and cleanup (H-01, P-21)

An account-menu item (**Storage and cleanup**, between File library and Documentation; view mode `storage`, `components/storage/`). Three tabs, each loaded only when opened (the measurements walk the disk). The Electron cache rows belong to the shell and are **not** here yet.

- **Overview** (`StorageOverview`): `GET /storage`. The total, one bar of the sectors (a project in the user's own folder is not EVA's storage: it is listed apart and kept out of the total), and a list with every sector's name, files and size (colour never carries the meaning alone). "At least N" when a measurement ran out of budget. The disk line, and a red warning when `disk.below_floor` ("EVA will not start uploads, file tools or shell commands below N free"). Refresh button; no polling. Working files and restore points: **Clear files not touched for N days** and per chat (the biggest chats are listed under the sector): `ClearDialog` = `POST /storage/clear-preview`, the server's notes, then `POST /storage/clear` with `confirm`; chats running a response are skipped by the server. Uploads: **Open file library**. Projects with their sizes; the database and logs sizes (shared, not in the total).
- **Clean up** (`CleanupPanel`): **Scan** (`POST /cleanup/scan`, changes nothing) → rows grouped by category (Leftovers, Chats, Working files, Restore points, Database). Each row: tick box, icon, title, one-line detail, what happens in words, **safety badge** (Safe / Check first / Review: icon and text, not colour alone), **action marker** (To the trash / Deleted immediately / Trash and delete / Compacts), size, age. Only rows with `selected_by_default` are ticked. A row opens to its items (plain titles, never paths or ids) with their own tick boxes; ticking items sends `item_ids`. **Clean selected…** opens a confirmation that repeats the two groups (moved to the trash: recoverable for 7 days; deleted immediately: cannot be undone), then `POST /cleanup/run` with `confirm`. Results: moved, deleted, given back by the database, **skipped and failed with the server's `message`**, and the items that were deleted because the trash was full. A 409 `cleanup_running` has its own sentence. "Nothing to clean up" and "lower bound" notes for an empty or `truncated` scan.
- **Trash** (`TrashPanel`): `GET /cleanup/trash`: title, size, "N days left", **Restore** (a chat's restore says it does not get back its library links, saved plans, wakeups or run detail; leftovers do not show that), **Delete now**, **Empty trash** (each with a confirmation); the capacity line and the **last automatic clearing**. Errors (404 gone, 409 something in the way) show the server's message. The tab shows the count.
- **Events:** `cleanup.trash_purge_started` / `cleanup.trash_purge_finished` refresh the trash and storage queries and appear in the notifications drawer with the server's `summary` ("Trash cleared: 3 items, 12 MB freed").
- **Upload refused for low disk (HTTP 507):** the chat's attach error shows the server's message as it is (it says how much is free).
- Not built: a low-disk **alert outside this page** (the banner is on the page; a global one would need the storage call on a timer, which is deliberately avoided); the cleanup log (`GET /cleanup/log`, an optional history link).

---

## Delegations and the run panel (G-003 / FE-05, T-04)

The work of a run is shown in a **right-hand panel** (the design of 2026-12-02, modelled on the summary rail of other agent tools): a *Progress* card (the checklist), a *Subagents* card, and a thread view per delegation, with one summary line per delegation in the message and a strip with the current task above the composer. It is built in four steps; this section grows with each.

**Step 1 (done): one delegation = (`agent_name`, `parent_call_id`).**
- `lib/delegation.ts`: `laneKey(agent, parentCallId)` and `delegatingCallId()` (the part before `#`; `parallel_delegate` ids are `<call id>#<position>`, `coordinate` ids `<call id>#p<phase>.<position>`). `SSESubagent` carries the new optional fields (`parent_call_id`, `parent_delegation`, `depth`, `provider`, `model`, `description`, `started_at`, `duration_ms`, `tokens`, `success`): **every one may be missing** (an older backend, an older lane).
- `chatStore`: `startSubagentDelegation(msgId, start)`, `appendSubagentEvent(msgId, key, …)`, `finalizeSubagentDelegation(msgId, key, …)`, `toggleSubagent(msgId, key)` take the delegation's key, never the agent name alone. Before, two delegations to the same agent got two cards that were both fed every event, and finishing one closed both.
- **A reconnect replays the whole stream from the first event**, so a `started` frame for a delegation that is already in the message **resets it** (appending would show every row twice). Consecutive `text` frames are joined into one row. A `failed` frame, or a `completed` frame with `success: false`, is a failure.
- `closeOpenSubagents`: when the stream ends (`done`) every delegation still open is closed as `cancelled` ("stopped"); nothing else would close it.
- The card shows the model and the server's own duration.

**Step 2 (done): the checklist (T-04).**
- **Data.** `event: tasks` always carries the whole list: `applyTasks` **replaces** the list with the same key (also what a reconnect replays), never merges. Lists are kept on the message that made them (`ChatMessageUI.tasks`, by `laneKey`): the main agent's (`orchestrator`, no parent call), the plan's (`source: "plan"`), and each subagent's (kept for the thread view). `lib/tasks.ts` has the helpers (`mainList`, `countable` / `doneCount`: dropped items do not count, `currentItem`, `closeItems`). When the stream ends, anything still open in a list that had no `final: true` becomes `not_finished` (`closeOpenTasks`).
- **Reload.** `GET /conversations/{id}/messages` returns the final lists as rows of type `tasks` (`detail`: `agent`, `parent_call_id`, `source`, `final`, `tasks`); `apiMessagesToUI` attaches each to its turn (it is not drawn in the message).
- **Where it shows.** The right-hand panel has a new **Run** tab (`components/run/RunPanel`): the *Progress* card (or *Plan* for a plan run) with its state (Working / Done / Stopped / Finished), "N of M", a progress bar and the list (`TaskChecklist`). Every status has its own icon and, when not obvious, a word ("failed", "not finished", "skipped", "dropped": dropped is struck through; colour never carries the meaning alone). A **Run** button in the top bar appears when the latest run has a list ("Run: 3 of 5 steps done") and toggles the tab; the tab shows how many steps are still open. A **strip above the composer** (`RunStrip`) shows the current step and "3 of 5" while the run works, and afterwards only if it ended with something not done ("A step failed" / "The run ended before everything was done"); a click opens the Run tab (`store/panelStore`: a component outside the shell asks the shell for a tab).
- **Not repeated.** The generic `task_list` tool card is hidden when the run has a checklist; in a plan run the plan card no longer lists the plan's steps again (its per-step verification rows stay).
- The Subagents card and the thread pane are step 3 (below).

**Step 3 (done): the Subagents card and the thread pane.**
- **Calls** (`api/delegations.ts`): `GET /conversations/{id}/delegations` (one row per delegation: `lane_id`, agent, `parent_call_id`, `parent_delegation`, `depth`, model, provider, description, status, duration, tokens, clipped `final_text`) and `…/{lane_id}` (its steps, `truncated`, its checklist). Daemon runs have the same two calls (`api.daemonList` / `daemonThread`, used in step 4). `record_available: false` means nothing was recorded; every field may be null (an older lane has no `parent_call_id`, no start time and `status: "unknown"`).
- **Which delegations belong to the latest run** (`components/run/useRunDelegations`): live they are the message's subagent blocks; after the run, or after a reload, the record is asked (once the stream is over, and again when a run starts or ends) and a stored row belongs to the run when the tool call that delegated (the part of `parent_call_id` before `#`) is one of the run's tool calls. A live block and its stored row are merged by key; the stream is the truth while it runs, the record has the fuller numbers afterwards.
- **The Run tab** now has the Progress card and the **Subagents** card (`SubagentsCard`): one row per delegation, indented by `depth`, with the agent's initial, model and duration, a status icon and a word. A row opens the delegation's thread in the same tab (`DelegationThread`: back arrow, name, model, duration, tokens, its own checklist, and its steps: its text, its tool calls, tool results in an expandable line with "failed" in words, errors, "only the first steps are shown"). While a delegation runs the thread is the stream's events; afterwards it is the record's thread. A delegation of an older run opens too.
- **In the message** a delegation is one line (`SubagentActivityCard`, "Delegated to scribe · deepseek-flash · done · 1.8s ›") that opens that thread; nothing streams into the message any more. After a reload the same line is drawn from the record under the `delegate_to_agent` / `parallel_delegate` call it belongs to (`DelegationLines`). The top-bar Run button also shows when there are only delegations ("Run: 2 subagents").
- Not built yet: the `coordinate` phases as lines (they keep their own card), the nesting tree beyond the indent (`depth` is used; a nested delegation was not tested), the checklist of a subagent shown under its delegating step.

**Step 3b (done): the whole chat, stop one delegation, background delegations.**
- **The Subagents card covers the whole chat** (`useRunDelegations` → `active`, `thisRun`, `earlier`): **Active** (running now, anywhere in the chat: a row with its elapsed time ticking, the tool it is in (`current_tool`, or the last tool call of the stream) and a **Stop** button), **This run** (what the latest run finished, in the order it started) and **Earlier · N** (older runs, collapsed, newest first, **Load more** with `next_before`; N comes from `total`). A thread of an older run opens too. The top-bar Run button shows whenever the chat has any delegation.
- **The list is paged.** `GET /conversations/{id}/delegations` takes `status`, `limit` (we ask 50: a cold read costs about 30 ms per delegation) and `before`; the first page is the newest 50, `total` is the chat's count. `?status=running` reads no delegation files, so it is polled every 3 s while anything runs (and not otherwise). While a run streams the lists are not asked: the previous data stays on screen (`keepPreviousData`).
- **Stop one delegation** (`POST /conversations/{id}/delegations/{lane_id}/cancel`): the `lane_id` comes on the `started` frame (null = no stored record: no Stop button). The row says "stopping…" until the lists show it ended; the parent run **continues** with a cancelled result (the model is told "Stopped by the user before it finished" and goes on, a plan may re-plan). A 409 reads "<agent> had already ended". The same button is in the thread header. Statuses: `cancelled` reads "stopped", `interrupted` (cut off by a restart or a crash; cannot be stopped) reads "interrupted"; a status the backend adds later reads "ended".
- **Background delegations** (`started.background`): they are **not closed when the run's stream ends** (`closeOpenSubagents` skips them); they stay Active with their clock ticking. Their end arrives on the event stream (`execution.completed` / `failed` / `cancelled` with `background: true`): the handler refreshes the lists and does not make a notification. The line in the message follows the merged row, so it does not say "running…" for ever.
- The stream's timestamps are epoch **seconds**; the store keeps milliseconds (normalised in `useSSE`).
- Not built: stopping a delegation of a daemon run (the backend has no call), the tree beyond the indent, the checklist of a subagent under its delegating step.

**Step 3c (done): a stop overrides the request.**
- **The `delegation` question.** After the user stops a delegation, a call that would start another subagent asks first (`approval_required`, `scope: "delegation"`, whatever the approval mode). The card reads "Start a helper again?" with **Don't allow** / **Allow**, the backend's `note` as it comes and the arguments open. **Don't allow does not stop the run** (every other scope does), and a timeout means the same: "The helper was not started. The run goes on."
- **A reason on Stop** (`StopControl`, optional, 500 characters): Stop still acts at once; a second button opens a one-line box beside it. The reason is sent as `{reason}`, shown on the row and in the thread, and the models see it. The store keeps it on the live block (`noteStopReason`) because the list is not asked while the run streams.
- **A background helper's question** has no chat stream once its run is over: `useDaemonApprovalAlerts` raises an alert with **Review** for `subagent_background` rows too, and builds the card from the running list's details if no stream has the question (that card then has no call arguments). The alert, the card and the Activity row name the helper.
- **`execution_mode` says what a run is, never `daemon_name`**: a background helper has a `daemon_name` too (its agent's name). Use `useAskerOfRun`, `helperLabel` and `needsAlert` (`hooks/useDaemonApprovals.ts`).

**Step 4 (done): the subagents of a daemon run.**
- The daemon run view (`DaemonRunDetail`) shows a **Subagents** card when the run delegated (`GET /daemons/{name}/runs/{run_id}/delegations`), and a row opens its thread in the same place (`DaemonSubagents.tsx`). No Stop: the backend has no call for a daemon run. The thread body is shared with the chat's (`components/run/ThreadRecord.tsx`).
- The daemon run view's own classes are `.u-drun` / `.u-drun-head`; `.u-run` / `.u-run-head` belong to the Run tab.

**Goal check, memory scope, project storage (2026-12-03).**
- A finished plan's **goal check** (`goal_verdict`) shows on the plan card: "goal not met" / "goal not confirmed" in the line; the verdict, the explanation (only if the answer does not already say it) and the criteria inside. The criteria come with the stored plan row, so after a reload.
- **Agent memory belongs to the conversation's project**; the session's `agent_scope_key` is ignored and not shown.
- **Project storage** is a collapsed "Storage" section of the project overview: `StorageOverview` with a `projectId` (measured when opened, never on a timer; clearing stays inside the project).
- **Server times without a zone are UTC**: read them with `lib/serverTime` (`formatDate` already does), never `new Date(...)`.
- **Low disk (H-01)**: `shell/diskAlert.ts` measures once after sign-in (never on a timer) and raises a lasting red card with "Open storage" when `disk.below_floor`; any later storage measurement raises or clears it (`syncDiskAlert`). The minimum shown is the backend's `floor_bytes`; the account's "EVA's data uses X" includes the database and logs, not the installed program. An alert that must not leave by itself sets `sticky`.
- **The right panel takes width from the page, not the window**: a grid that must reflow beside it uses a container query (`.po-body`), not a media query.
- **A chat opened during a run is re-attached** (`hooks/attachRunning.ts`): call `attachIfRunning` after loading a chat's messages. The stream replays from the start, so the turn's saved rows are dropped first, and a replayed question is shown only if the running list says it is still the open one.
- **A lost stream reconnects** (`useSSE` `recover`): never end a run's view on a read error; ask the running list and follow it again, or show the record.
- **Something that waits for the user** raises an alert with `desktop: true`: the usual 8s card, then under "alerts", plus a Windows banner when EVA is not in front (`lib/desktopNotify.ts`, never actionable). The same for chats, daemons and background helpers; `sticky` is only for the low-disk card.
- **A project chat is a chat too** (`viewMode: 'projects'` with `projectConvId`): ask `useChatOpen` / `useOnProjectPage` (`components/run/chatOnScreen.ts`), not `viewMode === 'conversation'`. `setProjectConvId('__new__')` empties the chat state: without that the first message went into the previous chat. Per-chat query data is kept on screen only for the same chat.
- **A live `tool_result` has no `is_error`** (the record does): `useSSE` reads `result.ok === false`, so a refused or failed call reads "failed" at once, not only after a reload.
- **One text size in the conversation** (`--fs-chat` 14px, `--fs-chat-meta` 13px in `tokens.css`): inside a message the size tokens are re-pointed, so a card in a turn uses `--fs-sm` for its text and `--fs-xs` for its meta and never its own number. Hierarchy is colour and weight; monospace only for code and arguments, never for a tool line's name.
- **The model's questions (`ask_user`) are a block in the turn, not a dialog** (`QuestionCard`, `QuestionBlock` in `chatStore`): `question_required` adds it, `question_resolved` (matched by token, so a replay never reopens an answered one) and `closeQuestions` (Stop sends only `cancelled`) close it. A question that nobody answers does not end the run, so its alert says the run "carries on by itself", unlike an approval's. The model's own `ask_user` call/result rows are hidden; the `question` history row is the record.
- **Task cards (`suggest_task`) are inline and never wait**: `SuggestionCard` shows the card; its state is the server's (query `['task-suggestions', conversationId]`, fed by the `task_suggested` frame and the `task.suggested` / `task.suggestion_resolved` events through `seedSuggestion`), never a copy in the chat store. Start leaves the user where they are. `GET /task-suggestions` answers `{ suggestions: [...] }`. The card is a header, the title, the description in full, then Dismiss and Start task in the footer (Dismiss is a button, not a × by the title) and has **no Options for now**: Start sends no body (the task's own message, in the offering chat's project). Choosing the project, editing the first message and per-chat model/reasoning/approval wait for a per-chat settings layer on the backend.
- **One card family in the conversation** (`.u-qp-wrap` > `.u-qp`): the question card, the task card, the inline tool approval and the "EVA asked" record are 480px wide and centred, with a header strip; the main button keeps the theme's accent colour (never a fixed colour: it must work in light and dark). Rows are separated by space, never lines. Sizes come from `--fs-card-head` 14px, `--fs-card` 13px, `--fs-card-fine` 12px (`tokens.css`, resolved at the root so the conversation's re-pointed tokens do not touch them; "Large" text scales them). A dialog card (plan approval, step limit) has a 15px header and a 14px sub-header. The summary row stays full width.
- **The question card is paged** ("‹ 1 of N ›"): the first option of a single-choice question is pre-selected; **Skip** skips the question on screen (sent in `skipped`; the record and the history row say "Skipped"), **Skip all** sends `dismiss`. Questions can be revisited before Submit (Ctrl+Enter). Skip on the last question sends at once: it hands its new skipped set to `send`, because the state update is not in that render yet (reading `skipped` there sent the pre-selected option as an answer).
- **Dialogs stay centred** down to 520px; only below that do they become a bottom sheet (`ui.css` / `ui-real.css`, `max-width: 519px`).
- **Removing finished child chats (P-29) is a dialog, not a card in the turn**: the request is a `RemovalBlock` in the turn (like a question); `RemovalDialog` (mounted in `MessageList`) shows the open one, and the block stays as a compact record (also rebuilt from the `removal` history row; `remove_children` tool rows are hidden). The chat tree and lists come from `useChildrenChoice` in `RemovalCard.tsx`, shared with the delete dialog's "Also remove the chats it started" section (`ChildrenPicker`): unticking a chat keeps everything below it, a running chat and a kept chat's items cannot be ticked (the backend skips them). `conversations.removed` drops removed chats in every window; words live in `lib/removal.ts`.
- **Messages between a parent chat and its children (P-30) are carried by EVA, not by any chat's stream**: a history row `type: "message"` and the stream frame `message_received` become a `peer_message` block (`peerMessageOf` in `lib/peerMessage.ts` reads `detail` / the frame's fields, the bracket line only on older rows; the line meant for the model is dropped; keyed by `message_id`, so a woken turn's first frame is not shown twice) drawn by `PeerMessageCard` on EVA's side, never as the user's bubble; the parent's or a child's name opens that chat. A message that woke the chat is a `user` item holding only that block (`isPeerMessage`: no edit, no Retry); one taken in by a running run (`how` `next_step` / `next_turn`) sits inside that turn (older rows without `detail`: after a tool result or the turn's first message). `useSSE` adds `message_received` to the run's turn (`addPeerMessages`; before the run's first frame it waits in `pendingPeer`). The `chat.message` feed event (`lib/chatMessageEvents.ts`) reloads and attaches a woken chat that is on screen and raises an alert for a held one. `message_parent` / `message_child` rows read "Sent a message to …".
- **EVA's default agents, skills and MCP servers are read-only (ORG-01)**: the shared pieces are in `components/defaults/DefaultsBits.tsx` (`DefaultMarks`, `ReadOnlyNotice` with its make-a-copy link, `DeletedDefaults` at the end of each list: `GET /defaults` items in state `deleted` with Restore, `clash` with "rename yours"); words in `lib/defaults.ts`. A default agent's page sends only its changed model / provider / step limit (plus `name`, which the schema requires); on/off is its own switch. A default skill's files are read-only (`readOnly` editor, no new file or delete); an MCP default has no edit form. Copy opens the copy's page (`setViewAgentDetail` / `setViewSkillDetail`; the agent and skill pages are keyed by name, so each gets a fresh form). Server refusals (`eva-…`, a default's name) are shown as the server words them. `defaults.clash` raises a warning alert.
- **The composer and Settings share one set of mode names** (`lib/modeOptions.ts`: Auto / Chat / Plan, Auto / Ask / Trust, Auto / On / Off); only the composer's help lines live in `ModesButton.tsx`. What each tool-approval mode says must match the backend: Auto never asks before ordinary calls (it still asks about risky actions, protected files, changes outside the workspace and project rules); Trust asks once per conversation, then approves for up to 7 days; read-only tools never ask. **Bulk clears** of memory (all user facts; one agent scope) go through `ClearMemoryDialog` and the backend's `confirm=true`.
- **The app-wide event feed is read with `fetch`, not `EventSource`** (`api/events.ts`): the server's heartbeat is a comment line that `EventSource` never shows, and a feed that dies silently raised no error there, so the page never learned of a run waiting for approval. Any bytes prove the feed alive; 75 s of silence (`FEED_SILENCE_MS`, 2.5 heartbeats) counts as lost and `useEventStream` connects again with a fresh token, reading the running list and daemons at once and again when the server has accepted the feed (it answers only with its first heartbeat, up to 30 s later). **Desktop banners** (`lib/desktopNotify.ts`) use a 12-character hashed tag, never the key: Windows drops a banner whose tag is 46 characters or longer.
- **A turn's work is folded** (`lib/activity.ts`, `ActivityGroup`): consecutive tool calls, reasoning and delegations are one muted line ("Ran 3 commands, read 2 files"); while the turn streams, the last group is the live line (spinner, what it is doing now, the time). The label comes from the model's `description` argument on shell calls, then the delegation, then the tool and its argument, then the first words of reasoning. Between calls the line keeps what the group has done so far; while the run waits for the user at the step limit it says "Waiting for your answer" (no spinner, no clock). A failed call counts when its result carries an error (`callFailed()`), not only when `is_error` is set. Text, plans, questions and errors stay in the page and end a group; calls that are never drawn do not split one. A streaming reply no longer gets a left bar or indent, and the blinking cursor shows only after streamed text. A disclosure's chevron follows its label (labels share the text's left edge) and its opened body has no rule or indent. The run footer and the plan strip use the 760 px column (`.u-run-foot`). Lists keep their markers (the reset removed them).
- **The step limit has a third answer and a setting (P-32)**: Settings > Behaviour has "When a task reaches its step limit" (`step_limit_mode`: *Ask me* or *Keep going*), and the question that appears at the limit offers *Stop here*, *Allow more* and *Keep going for this task* (`keep_going: true` on the extend call, until that task ends). `step_limit_mode` is not defaulted in the session store, because the autosave sends the whole config and a default sent before `GET /session` loads would reset a stored value. At the backend's safety ceiling (300 tool calls) the question says so (`ceiling`, `tool_calls_total`): "Safety limit reached (N tool calls) ... the most it will make without checking with you", without the extensions count; the third button then says "Keep going for another N calls" (N = the ceiling of the task's first question, kept per task in sessionStorage by `lib/stepLimit.ts`). The "Step extensions" row says that 0 stops at the limit with EVA's best answer and does not remove the limit.
- **Packaged installs, support and privacy**: `electronAPI.isStoreBuild` (typed in `electron.d.ts`, read by `lib/storeBuild.ts`; absent = false) hides every update prompt, because a packaged (MSIX) install is updated by the system, not by the app. Settings > About has a **Support** row (the address from `lib/edition.ts`; a brand file without one shows no row; plain text: nothing here opens a mail program or a browser) and a **Privacy policy** row whose dialog (`settings/PrivacyDialog.tsx`) renders `docs/PRIVACY.md` as plain text, links drawn as text; the row also prints the public address the policy is published at (`PUBLIC_REPO_URL` in `lib/edition.ts`) as selectable plain text, never a link. Changelog and policy lists keep their bullets (`.eva-changelog`). A build may ship without `docs/CHANGELOG.md` or `docs/PRIVACY.md`: `docExists()` (`lib/changelog.ts`) asks once per file, and when it is missing the What's new entries (account menu, About row, search entry, Welcome buttons; and the dialog an update would open) or the Privacy policy row are not offered. What's New finds its section by exact version (`1.0.0` and `1.0.0.0` both find `## v1.0.0`). The docs are copied into the build from `EVA_DOCS_DIR` (default `../docs`) into `dist/docs/`.
- **Desktop-only settings ask the desktop app, not the backend** (`window.electronAPI`, typed in `electron.d.ts`; every call is optional-chained so the browser and older desktop builds just do not offer them). "Start EVA when I sign in" (Settings > About) uses `getLoginItem` / `setLoginItem` through `useLoginItem`; the row is rendered, and searchable, only when the bridge says `supported`.
- **Two kinds of throwaway files, two names**: "Working files" is H-01's `scratch` (a chat's whole working folder, results included); "Scratch space" is P-27's `scratch_space` (`.eva/scratch`, throwaway material runs clear themselves, expires 7 days after the chat's last message). Never mix the names. Trash items of `kind: "scratch"` get a reason line in `TrashPanel` ("Cleared by the model" / "Removed because the chat was idle") from `extra.reason`, else from the documented titles, because the trash list does not send `extra` yet.
- **A daemon runs once at a time**: start one with `hooks/useDaemonTrigger` (and render its `dialog`), never `daemonsApi.trigger` directly; it asks before queueing. The daemon events (`daemon.triggered`, `daemon.updated`) refresh the daemon views; nothing polls. A start earns a notification row only if the user queued it or its `source` is `schedule` (`lib/daemonStarts`). A daemon has an interval **or** a clock schedule (`schedule_cron`, written by the presets of `DaemonClockSchedule` and explained by the preview endpoint); save one and send null for the other; show `schedule_text`, not the cron line. Custom is a form (time or every N hours, days of the week or month, months) that writes the line; the typed line is behind "Edit as a cron line". Every change in `DaemonClockSchedule` is computed from its `latest` ref, so quick clicks are all kept; a failed preview says so with Try again.
- **A question must not outlive its run**: Stop works while a plan or step-limit question waits. `chatStore.closeQuestions` runs on the stream's `cancelled` / `done`, and the `*_resolved` events close it too.
- **All three pauses are events**; nothing polls the running list for chats. `useEventStream` has it read again on those events and each time the feed connects. A new pause kind must return early there, or it becomes a notification.

---

## Rewind, undo, fork and Summarize from here (TR-08, TR-09)

A **⋯ menu** on every user message (`MessageMenu`, next to edit and copy) has three items. All three work on the turn that starts at that message, which is why they are on user messages only: a live reply has a local id until the conversation is reloaded, while a user message gets the backend's id from `POST /chat`.

| Item | Calls | Result |
|---|---|---|
| **Rewind to before this message** | `GET …/rewind-preview?to=` then `POST …/rewind` | The `RewindDialog` (below). Afterwards the conversation is reloaded, the message goes back into the message box, and an Undo bar appears |
| **Fork from here** | `POST …/fork` `{from_message_id}` | A new conversation up to the end of that turn is opened (in a project it stays in the project view and the header title follows). A note says the original is unchanged, plus `skipped_protected` / `may_differ` when the backend lists any |
| **Summarize from here** | `POST …/summarize-from` | Nothing is removed. The conversation is reloaded and a `summary` row appears where the summary starts |

- **The dialog** is filled from the preview and changes nothing until **Rewind** (the backend refuses without `confirm: true`). The three modes have fixed names and descriptions (`MODE_INFO` in `lib/rewind.ts`; the documentation has the same text): *Restore conversation and changes* (default), *Restore conversation only*, *Restore changes only*. The two that touch changes appear only when `has_changes` is true; otherwise it is the plain conversation rewind with no choice. Sections that do not apply to the chosen mode are hidden (conversation only: no changes lists; changes only: no removed-messages count and no memory facts).
  - **Will be put back:** files (name in front, folder small and muted, `restore` / `delete` / `remove folder`), other changes (daemons, agents, memory entries … as a sentence each), shell commands with counts.
  - **Changed since EVA last wrote them:** one checkbox per conflicting file, ticked by default (put back after a safety copy); unticking sends the path in `skip_paths`.
  - **Cannot be undone** (amber): emails, commits, external calls. **Not restored:** protected files (name only), files over the size limit. `restore_points_missing` says "N files can no longer be restored".
  - **Memory facts:** the Delete / Keep choice (with "Always do this") appears only when facts were learned and the user's standing choice is `ask`. A standing `delete` / `keep` is shown as a line and sent. A 409 `memory_choice_required` opens the choice and asks again.
  - A conversation from before the record (the preview has `from_message_id: null`) says it can be read but not rewound.
- **Undo.** `MessageActionsLayer` asks `GET …/rewind/state` for the active conversation and shows "Rewound: … You can undo it until you send the next message." with **Undo** (`POST …/rewind/undo`, which reloads the conversation, brings back files and the summary row, and clears the message box if it still holds the put-back text). The state is asked again whenever a response starts, because the next message closes it. A 409 `too_late` has its own text.
- **Edit and Retry** keep the changes EVA made in the removed turns by default. When the preview says those turns made changes that can be put back, an inline checkbox "Also undo the N changes EVA made after this message" (off by default) appears under the edit box and next to Retry and is sent as `undo_changes=true`. Most edits never see it.
- **The summary row.** `type: "summary"` rows come back immediately before the message the summary starts at, as an assistant row whose `detail` has `summary`, `from_message_id` and `messages_covered`. `apiMessagesToUI` makes it its own list item (never part of the turn before it) and `MessageList` draws `SummaryRow`: a collapsed "Summary from here · covers N messages" with the markdown text on expand. A rewind or an edit before it removes it, a rewind after it keeps it, Undo brings it back, a fork that includes it keeps it. `prependMessages` never joins it onto the previous turn when paging.
- **Settings.** *Session Settings → Rewind* (`RewindSettings`) shows and changes `memory_fact_rewind_choice` (ask / delete / keep) with `PATCH /session/permissions`, not through the autosave (the autosave sends the whole config; `POST /set-session` keeps the saved value when it is not sent).

---

## Navigation

There is no icon rail. The sidebar (`src/shell/Sidebar.tsx`) has the EVA logo (opens About/Welcome), a **Chat | Projects** toggle, the list for the chosen mode and the **account menu** at the bottom (Settings, Capabilities, Documentation, What's new, an update item when one is ready, Log out). The sidebar can be hidden and shown on wide windows (remembered in `localStorage`) and is a drawer below 900px.

- **Capabilities** (Tools, MCP servers, Skills, Sub-agents, Daemons, Hooks, Memory, Knowledge base) is a page with its own list on the left (`CapsNav.tsx`); the top bar's back arrow returns to the chat. Each entry still opens its screen through the chat store's `viewMode`.
- **Settings** is a window (`src/settings/`), not a view mode. Anything that used `uiStore.openProfileModal(tab)` now lands on the matching page (`profile` → Account, `providers` → Models and providers, `account` → API keys).
- **Avatar health ring and dot:** green = backend ready, amber = connecting, red = unreachable. The same state raises the locked "backend unreachable" card, which clears itself when the health check succeeds again (`useServerStatus`).
- **Top bar:** chat title (click to rename) with the project and the chat-actions menu, the balance chip, the alerts chip, the Preview toggle and the bell. The right-hand panel (Alerts, Notifications, Activity, or Preview) is one slot.

## Project Panel

### Creating a project

The sidebar **"New project"** quicklink (`WorkspacePanel.tsx`) calls `setViewProject('__new__')` directly — same `'__new__'` sentinel convention as `setViewDaemonDetail`/`setViewAgentDetail` — landing straight on `ProjectCreateView` (`ChatView.tsx`), a full-page `.detail`-style form matching the Daemon/Agent create pattern (back button, `dh-title`/`dh-sub` header, `Create Project` action in the header, `.form-section`/`.form-row` body). Fields: Name, Synopsis (required), Description (optional), and an "Use existing folder as workspace" toggle for an external absolute server path. On success, navigates straight into the new project's overview via `setViewProject(id)`.

`ProjectsBrowseCard`'s empty state (no project selected, `projectBrowseId === null`) also has its own "+ New Project" button that routes to the same `'__new__'` view.

Projects have a **three-state lifecycle** enforced in the UI:

```
active  ──Pause──▶  paused  ──Resume──▶  active
                        └───Archive──▶  archived (terminal)
```

Direct archive of a live project is blocked — must pause first.

Each project expands to sub-tabs: **Overview**, **Conversations**, **Agents**, **Daemons**, **MCP**, **Files**.

The **MCP sub-tab** (`ProjectMCPTab`) shows MCP servers scoped to that project with full CRUD:
- Transport badge, health dot, sync button, enable toggle, edit (returns to project tab on close), delete

---

## MCP Panel

`MCPPanel.tsx` handles global (non-project-scoped) MCP servers. Each server row has:
- Health dot + transport badge + enable toggle + sync button + edit + delete
- **Expand chevron** → `ServerDetail` panel with three tabs:
  - **Tools** (default) — lists tools from `GET /mcp/{id}/tools`, capped to 3 visible rows + scroll
  - **Resources** — resource listing
  - **Prompts** — prompt listing

`ServerDetail` is a named export reused by `ProjectMCPTab` — no duplication.

**Global vs project-scoped:** Global lists filter `!x.project_id` — servers, agents, and daemons assigned to a project are hidden from global views and only appear in their project tab.

---

## API Integration

### Provider & Model Selection

- `GET /providers/list` → `ProviderListItem[]` — curated list with `is_configured`, `is_native`, `is_local`
  - Used by the Account tab provider dropdown (dynamic — no hardcoded list)
  - `is_local: true` providers (Ollama local) are excluded from the API key dropdown and handled via a separate host URL field
- `GET /providers/{provider}/models` → live model list (5-min TTL cache on backend)
- `GET /providers/{provider}/models/{model_id}/capabilities` → per-model feature flags + pricing
  - Cached in TanStack Query under key `['capabilities', provider, model]` — shared across WorkspacePanel, SessionPanel, and MessageInput toolbar
  - Key fields: `supports_reasoning`, `reasoning_levels`, `reasoning_can_disable`
- `POST /providers/models/refresh` → invalidate TTL cache

**424 handling:** `GET /providers/{provider}/models` returns `424` when no API key is configured. SessionPanel shows an inline amber banner.

### Provider Balance (`GET /providers/{provider}/balance`)

Remaining credit on the provider account, in one shape for every provider (`ProviderBalance`: `supported`, `reason`, `available`, `currency`, `usable`, `details`, `source`, `as_of`, `stale`). Kimi, DeepSeek and Ollama Cloud have a balance API; every other provider answers `200` with `supported: false` and a reason (it needs no key). Errors are `404`, `424` (`EVA_KEY_NOT_CONFIGURED` / `EVA_KEY_REJECTED`), `429` and `502`, never `401`. The backend caches an answer for a minute.

- `hooks/useProviderBalance.ts` holds one query per provider, `['balance', provider]`, with a one-minute `staleTime`, shared by the chat-header chip, the banner and the Providers page. A failed refresh keeps the last figure, which is marked "old". A finished run refreshes it, but only if it is more than a minute old.
- Shown in three places: `BalanceChip` beside the model chip (and a Balance row in its popover), `BalanceBanner` at the top of the chat area, and `ProviderBalance.tsx` on the Providers page (a line on each card plus a detail block for the selected provider with a manual refresh).
- Only providers with a stored key are asked. A provider with no balance API shows nothing in the header; the Providers page shows the reason and, from `/providers/costs`, a "Spent in EVA" figure labelled as an estimate (never in place of a balance, never "0").

### Reasoning Level Control (`ReasoningControl.tsx`)

`src/components/ui/ReasoningControl.tsx` is the single shared component used by WorkspacePanel and SessionPanel. The chat toolbar (`MessageInput.tsx`) uses the same logic in popover form. All three surfaces follow identical rules:

- `supports_reasoning: false` → control hidden entirely
- `supports_reasoning: true`, levels ≤ 1 → binary toggle; `canDisable: false` forces it always-ON
- `supports_reasoning: true`, levels ≥ 2 → segmented pill picker; Off segment omitted when `canDisable: false`
- Caps loading (`undefined`) → shown optimistically with full level range

`POST /set-session` may snap an unsupported level to the nearest valid one. All three save paths read the response `reasoning` field and sync it back to the session store, and the auto-save and picker paths show the response `warnings` as a notice (`SessionNotices`). `useReasoningGuard` (mounted once in `ChatPage`) acts first: when the selected model always reasons and no level is set, or the level is one the model does not offer, it picks the model's closest level straight away and says so, so the picker never holds a level it does not list.

### Secrets / API Keys

- Provider dropdown populated from `GET /providers/list` — ollama_cloud and all future providers appear automatically
- Configured providers show a green glowing dot in the dropdown
- `POST /secrets/{provider}` → write-only key upsert
- `GET /secrets/ollama/base-url` / `POST /secrets/ollama/base-url` → Ollama host management

### MCP

- `GET /mcp` → list servers (filtered by project_id if scoped)
- `POST /mcp` → create server config
- `PATCH /mcp/{id}` → update
- `DELETE /mcp/{id}` → delete
- `POST /mcp/{id}/sync` → re-sync tools/resources/prompts from live server
- `GET /mcp/{id}/tools` → tool list (from DB cache, no live connection needed)
- `GET /mcp/{id}/resources` → resource list
- `GET /mcp/{id}/prompts` → prompt list

### Memory (Sensitive Gate)

`GET /memory/agent` returns entries; entries with `sensitive: true` are gated from agent tool access.
When the agent tries to recall a sensitive entry, the backend injects a `[SENSITIVE: entry_id=… scope_key=…]` placeholder into the response.
`MessageItem.tsx` parses this placeholder and renders a `SensitiveMemoryCard` in-line:
- Grant access for 1 hour → `POST /memory/agent/{scope}/{id}/grant-access`
- Revoke → `DELETE /memory/agent/{scope}/{id}/grant-access`

### Projects

- `GET/POST /projects` — list and create
- `PATCH /projects/{id}` — update name, status (`active`/`paused`/`archived`), workspace path
- `GET /projects/{id}/artifacts/{type}` — read `.eva` workspace files
- `GET /projects/{id}/files` → file browser tree
- `POST /projects/{id}/files` — upload (triggers async RAG ingestion)
- `GET /projects/{id}/conversations|agents|daemons|mcp` — sub-resource listings

### Event Stream

- `GET /events/stream?sse_token=…` — persistent SSE opened on app mount via `useEventStream`
- Events pushed to `notificationStore`; bell icon shows unread count
- Approval and cancel events (Q-15): `execution.awaiting_approval` and `execution.approval_resolved` (the wait of a run) and `daemon.cancelled`; see "Daemon runs that wait for the user's answer" below. `approval_resolved` is not a notification of its own: it only clears what was shown.

---

## Design System ("Quiet graphite")

Tokens live in `src/styles/tokens.css` (see "UI structure and conventions" above for the rules). Neutral surfaces, one user-selectable accent, depth from borders, light / dark / system themes, density (compact / normal / comfortable) and text size (normal / large). Appearance is chosen in Settings > Appearance and stored on this computer; `public/theme-boot.js` applies it before first paint.

Fonts: **Inter** (UI) + **JetBrains Mono** (code, IDs), self-hosted via `@fontsource` and imported in `src/fonts.ts` (no CDN: the packaged CSP blocks it; not a CSS `@import`).

Layout constants: sidebar 280px (248px below 1200px), right panel 380px (wider for Preview), breakpoints at 1200px and 900px.

---

## Documentation Viewer

EVA ships a built-in documentation viewer accessible via the `Library` icon in the NavRail (`viewMode: 'docs'`).

**Content:** markdown files live in `docs/` (the repository's canonical docs folder, source of truth). `vite.config.ts`'s `viteStaticCopy` plugin copies `../docs/**/*` and `../docs/*.*` into the frontend's served output at `dest: '.'`, so a file at `EVA/docs/01-introduction/01-getting-started.md` is served at `/docs/01-introduction/01-getting-started.md` — both in `vite dev` (via the plugin's dev-server middleware) and in the production build (`dist/docs/...`). `DocsPanel.tsx` fetches these paths directly — no backend endpoint required; works fully offline in Electron.

> **Gotcha:** the two `viteStaticCopy` targets must use `dest: '.'`, not `dest: 'docs'` — the plugin already preserves the `docs/` path segment from the `../docs/**/*` glob itself (it strips only the leading `../`, not the `docs` folder name), so an explicit `dest: 'docs'` doubles it into `dist/docs/docs/...`, which 404s and silently falls through to the SPA `index.html` fallback (a bare `data:` fetch with no content-type check will show raw HTML instead of markdown — this bit `WelcomePanel.tsx`'s changelog fetch too, fixed separately with a content-type guard). Fixed 2026-07-11; verified against both `vite dev` and a real `vite build` output.

**To update docs:** edit files directly under `docs/`. The viewer's nav tree is not hand-maintained in the frontend — `useDocsIndex()` (`src/lib/docsIndex.ts`) fetches `docs/manifest.json`, which `viteStaticCopy` ships with the docs, so a new page appears once it's in the manifest; no frontend edit needed. `DocsPanel.tsx` shows a skeleton/spinner while the manifest loads and a \"Could not load the documentation index\" message if it fails; prev/next navigation is suppressed until it's available.

**Layout:**
```
[DocsSidebar 252px] [Article max-width 780px] [On-page TOC 196px]
```

- **Sidebar** — collapsible section groups, active page teal highlight
- **Article** — breadcrumb, `react-markdown` + `remark-gfm` + `rehype-highlight`, code copy button, prev/next navigation cards
- **TOC** — H2/H3 anchors with `IntersectionObserver` active-heading tracking

**Behaviour:**
- Entering docs: WorkspacePanel auto-closes and cannot be reopened alongside docs
- Chat input (`MessageInput`) is hidden in docs mode
- Re-clicking the Library icon exits back to conversation

---

## Welcome Page (WelcomePanel)

An "About EVA" page accessible via the EVA logo in the NavRail. Implemented as a full-screen `viewMode: 'welcome'` panel — same workspace-exclusion rules as docs mode.

**Content:** Hero (`eva-main.svg`), Beta badge, "What is EVA?" (3 paragraphs), "Why EVA is Different" (2×2 feature card grid), "Know Your EVA" (Getting Started + Full Docs links), amber disclaimer box, footer.

**First-login trigger:** `ChatView` reads `username` from `useAuthStore` and checks `localStorage.getItem('eva_welcome_seen_<username>')`. If absent, calls `setViewWelcome()` and sets the flag. Flag is per-account so different users on the same browser/Electron install each see the welcome page exactly once.

**To re-trigger for testing:** `localStorage.removeItem('eva_welcome_seen_<your-username>')` in the browser console, then reload.

**Closing behaviour:** The `×` close button calls `setViewConversation()` AND opens the workspace panel — implemented via `useOpenWorkspace()` context hook exported from `AppShell`.

**Workspace guard (`AppShell`):** A synchronous `showWorkspace` derived variable prevents workspace from rendering alongside welcome or docs — no frame-gap flash:
```tsx
const showWorkspace = view === 'workspace' && viewMode !== 'docs' && viewMode !== 'welcome'
```
Clicking the workspace icon from welcome/docs exits the full-screen view and opens workspace alongside the conversation.

---

## Key Quirks & Gotchas

| Topic | Detail |
|-------|--------|
| `/tools` response | Plain `[]` array (not `{tools: []}`) |
| `/providers/list` response | Plain `[]` array (not `{providers: []}`) |
| `/rag/files` response | `{files: []}` — must extract `.files` |
| `Conversation.id` | Not `conversation_id` |
| `Message.id` | Not `message_id` |
| Login body | `application/x-www-form-urlencoded` (OAuth2PasswordRequestForm) |
| SSE field names | Backend sends `call_id` / `arguments`; frontend normalises to `tool_call_id` / `tool_input` |
| SSE trigger | `useSSE` only opens when BOTH `conversationId` AND `executionId` are set |
| `tool_result` events | Backend only sends these after agent changes (2026-06-22). `finalizeMessage` sweep handles older sessions |
| Provider dropdown | Uses `GET /providers/list` — never hardcode provider IDs in the frontend |
| `is_local` providers | Ollama local (`is_local: true`) uses a host URL, not an API key — handled separately in Account tab |
| Project-scoped items | Agents, daemons, MCP servers with a `project_id` are filtered from global list views |
| MCP return navigation | `mcpReturnProjectId` in chatStore tracks where to return after closing MCP edit from a project tab |
| Docs content source | `docs/` is the source of truth — `viteStaticCopy` copies it into the served `/docs/...` path at both dev and build time (`dest: '.'`, not `'docs'` — see Documentation Viewer section) |
| Project creation | `setViewProject('__new__')` opens the full-page create form — same `'__new__'` sentinel convention as `setViewDaemonDetail`/`setViewAgentDetail` |
| `UserProfileModal` | Named export from `WorkspacePanel.tsx`; rendered at AppShell root level so it opens regardless of panel state |
| Reasoning `canDisable: false` | Button/toggle shows forced-ON; picker opens but Off option is hidden. `useReasoningGuard` replaces a missing level with `snapReasoningLevel('medium', levels)` ("low" for Kimi, whose levels are low / high / xhigh) before the backend's own null → "medium" default, which is not snapped to the model's levels, can leave an invalid one in the store |
| Reasoning snap sync-back | `POST /set-session` may adjust the reasoning level; all save paths read `data.reasoning` from the response and update the store, and the auto-save and picker paths add `data.warnings` to `sessionStore.notices` (they used to be discarded). Notices are cleared when the provider or model changes and by the banner's ×; the profile modal still shows its own warnings after Save |
| Welcome first-login | `localStorage` key `eva_welcome_seen_<username>` (per-account) — remove it in the console to re-trigger the welcome page |
| `useOpenWorkspace()` | Hook exported from `AppShell.tsx` — any descendant can call it to open the workspace panel without prop drilling |
| EVA logo assets are transparent SVGs, shown through `<img>` | `public/eva-icon.svg` (nav rail, empty state), `public/eva-main.svg` (Welcome), `public/eva-main-no-underline.svg` (Auth). Always `<img src>`, never inlined: the files share gradient ids (`g`, `ul`, `ug`), which collide if two are inlined on one page. Use the transparent variants, not the `-on-black` ones: the app surface is `#06090F`, so a baked-in `#000` background shows as a box. The icon is exactly square; keep it so (the old 180x190 PNG was stretched about 5% by its square `<img>` boxes). In `EmptyState` it is 62 px, not 64: the `.empty-mark` tile has a 1 px border, and the global `img { max-width: 100% }` would clamp a 64 px width to 62 and squeeze it. The SVGs are traced polygons (straight segments only), fine at UI sizes but faceted at poster scale, so keep the designer's source file as the real master. PNGs (favicon, apple-touch) are exported from the icon PNG, since SVG is not accepted there. |
| Keep `tailwindcss` and `@tailwindcss/vite` on the same version | The plugin (and `@tailwindcss/node`) pins its own `tailwindcss`, so bumping only one leaves a second, older compiler nested in `node_modules`: builds still work, but it is an unsupported mix. Bump them together (both are 4.3.3). `@radix-ui/react-scroll-area` and `@radix-ui/react-toast` are declared in `package.json` but no code imports them, so their version has no effect on the UI. |
| Balance display rules | Never add amounts in different currencies (DeepSeek can hold CNY and USD: `available` is `null` and every amount is in `details.balances`). `usable === false` is the only reason to warn; `usable === null` means unknown and shows no warning. `supported: false` means no balance exists: show nothing, never a "0". Ollama Cloud's percent plans have no dollar figure (`available: null`): the short form is the smallest window left. `stale: true`, or a failed refresh with a figure on screen, means "out of date", not an error. Provider failures are never 401, so none of them is an expired session. A 429 carries the wait in `detail.retry_after` (seconds; `client.ts` drops response headers, so the body is the only place it arrives): `balanceErrorText()` shows "Try again in N seconds", with a fallback when it is absent. |
| Two different "tool args" fields | **Live SSE** tool-call blocks use `arguments`, normalised to `toolInput` on the in-memory block. **Historical reload** (`GET /conversations/{id}/messages`) uses a completely separate `Message.tool_args` field, read by `apiMessagesToUI()` in `chatStore.ts`. Don't assume one name covers both paths — this exact mix-up caused tool arguments to go blank after a reload (fixed 2026-07-13) |
| `ExecutionMetrics` field names | Backend sends `duration_ms` (not `total_duration_ms`) and `tool_calls: ToolCallMetric[]` (no scalar `tool_calls_count` — derive the count from `.length`). `ExecutionFooter` in `ChatView.tsx` |
| `ExecutionFooter` visibility | Only renders while `chatStore.activeExecutionId` is set — that's ephemeral session state (reset on conversation switch/reload), not restored from a persisted "last execution" on the conversation. Don't expect it after a fresh page load on an old conversation |
| Internal-process UI | Tool calls, reasoning, subagent activity, coordinator phases, plan/step/verify/replan trace, and inline errors all render via the shared `InlineDisclosure.tsx` primitive — a single muted collapsed line + chevron, no bordered/tinted cards, no emoji. Build new passive info surfaces on top of it rather than a bespoke card |
| PEV narration is structured, not text | The backend's PEV loop (`pev_runner.py`) no longer writes "Planning…"/"Verifying step…"/etc. as markdown into the answer text — it's all carried on the `step_progress` SSE event (`SSEStepProgress` in `types/api.ts`), rendered by `PlanTraceCard.tsx` via `chatStore.applyStepProgress()`. If you see raw narration text in an answer again, that's a backend regression, not a frontend rendering gap |
| `tool_name` on reload | Every `tool_call` row and its `tool_result` row carry `tool_name`. `apiMessagesToUI()` still takes the name from the matched result when the call has none (rows from before the record), and a call with no result row at all is closed as "not run". `ReActStepCard` was removed: history now uses the same `ToolCallCard` as the live view |
| A message you just sent has a local id | `addUserMessage` gives it a client uuid. Edit and retry cut the transcript by id, so the id must be the backend's: `POST /chat` returns `user_message_id` and `setMessageId` swaps it in. Without it the cut deletes nothing and a retry leaves two copies of the message in the transcript (found live 2026-11-26) |
| Plan steps repeat an index after a replan | The planner numbers the new plan's steps from 0 again, so the plan block of a replanned run has two steps with index 0. `PlanTraceCard` keys its rows by position, never by `index` |
| Rejecting a tool approval cancels the run | The backend ends the run ("Cancelled by user") and cuts it from the record; only the refused decision is kept, as a `Denied: <tool>` row. The call card closes as "not run" because no result arrives |
| `approval_required` has `args_preview`, not `tool_input` | The backend sends the arguments as compact JSON text (sensitive keys redacted, long values cut) in `args_preview`. The card used to read `tool_input`, so "View arguments" was always empty. `lib/approval.ts` `parseArgs()` reads `args_preview` and still accepts `tool_input` |
| Long arguments are JSON-encoded | A file's content or a script in `args_preview` has `\n` for every line break (up to 4,000 characters per value, about 8,200 for `script_save`). Printing the JSON gave one unreadable line; `argFields` decodes each value and the card shows it in a scrollable box |
| The risk card has no "for the conversation" | `scope: "risk"` is recorded by the backend per call only. The card says so and never offers the wider approval the `path` and `policy` cards do |
| Project artifact names | `GET /projects/{id}/artifacts/{name}` accepts only `policies.eva`, `tasks.eva`, `knowledge.eva`, `journal.eva`, `errors.eva`, `project.eva` and answers `{filename, content}`. A bare `policies` is a 400. The project tabs sent the bare name and read the answer as text, so Tasks / Knowledge / Policies / Errors all showed "Not available" until 2026-11-27 (`projectsApi.getArtifact`) |
| Journal line format | One line per run: `[ISO agent=eva turn=N] Execution <id> completed. Artifact updates applied: N. Changes: file (+a/-r): +"…" -"…" (+N more) \| file2 … Policy change(s) waiting for your approval: N.` A changed line can itself contain `"` and ` \| `, so `lib/journal.ts` splits files only at ` \| name.eva (+a/-r):` and items only between a closing quote and the next `+"` / `-"`. A last item with no closing quote means the backend cut the part at 1200 characters |
| The Journal tab had no sidebar entry | The artifact type `journal` existed but `PROJECT_CHILDREN` in `ProjectsTab.tsx` did not list it, so the tab could not be opened. Added (2026-11-27) |
| Live assistant messages have local ids | Only a user message gets the backend's id (`user_message_id`). Rewind, fork and summarize therefore anchor on the turn's user message and the ⋯ menu is on user messages only; any message of a turn works for the backend, which cuts at the turn's start |
| `messages_removed` counts records | The rewind answer's `messages_removed` counts every record (tool calls and results too: 29 for three short turns). The Undo bar uses the number of the user's own messages the screen showed from that point instead |
| The ⋯ list is drawn in a portal | A message animates in, which makes it its own stacking layer; a list drawn inside it sat under the messages below it. `MessageMenu` draws at `document.body` with fixed position and closes on scroll |
| The preview takes a moment | `GET …/rewind-preview` scans files (about two seconds on a small workspace). The dialog shows "Checking what a rewind would do…" and the paths in it are absolute (`PathLabel` shows the name first, the folder muted, the full path as a tooltip) |
| Rewind answer: a skipped file is listed twice | A conflict the user left alone is under `files` (status `skipped`) and in `conflicts_skipped`; `rewindResultLine` counts it once |
| `GET /executions/{id}/stream` does not exist | The old daemon monitor opened it (it answered 404) and showed nothing. The only execution stream is `GET /eva_response?conversation_id=<id>`; for a daemon run the id is the **daemon's** id and the stream follows its latest run. The monitor now uses the stream only to read a pending question and `GET /daemons/{name}/executions` for the latest run; `useExecutionReplay` and its constant are gone |
| `runs/last` answers one run, from the last 50 | Not a list, and never older than the last 50 runs of a daemon (a daemon that runs every minute: about 50 minutes). The row can outlive its record (`record_available: false`). `outcome` picks which run; the picker resets when another daemon is opened (`key={name}`), otherwise "Last failed" stayed selected on the next daemon |
| A daemon's `approval_required` chunks stay in the buffer | A second question adds a second chunk and an answered one stays; treat the last chunk as live only while the running list says `awaiting_approval` |
| `memory_fact_rewind_choice` is not set by `POST /set-session` | It is saved by `PATCH /session/permissions` (and by "Always do this" in the dialog). `/set-session` keeps the stored value, so the autosave cannot undo it |
| Never default `policy_approval_mode` / `protected_paths` in `sessionStore` | `useSessionAutoSave` posts the whole config. A default (`protected_paths: []`) sent before `GET /session` has loaded would overwrite the user's real list. Left unset, the backend keeps the current values; the UI reads them with a fallback |
| Daemon `event_subscriptions` | Real field, round-trips correctly through create/edit (`DaemonConfigResponse` + `DaemonRegistry.upsert()` on the backend). `POST`/`PUT /daemons` is a full-object upsert, not a patch — the edit form must always send back whatever it read from `GET`, same as every other daemon field |
| Daemon form required fields | "System Prompt" (starts read-only behind an edit icon) is required; "Trigger Message" (plain input, always editable) is optional — easy to conflate. `handleSubmit` auto-opens the System Prompt editor if validation fails on it |
| `POST /cancel` is fire-and-forget | Backend returns 200 the instant it sets a Redis flag — it does NOT mean the run has stopped or that `ExecutionMetrics` are final. Never flip `isStreaming` on this response's `onSuccess`; use `chatStore`'s `stopRequested` flag to show a "Stopping…" state instead, and let the real `done` SSE event (via `setStreaming`) be the sole authority for ending a run. Flipping early caused `ExecutionFooter` to permanently cache blank token/duration data (its `useQuery` has `staleTime: Infinity`) — fixed 2026-07-17 |
| `cancelled` SSE event | Sent by the relay right before `finish`/`done` when a run is stopped (`{"reason": "user"}`). Handled in `useSSE.ts` — appends a "_Cancelled by user._" acknowledgment. Deliberately does not touch `isStreaming`; `done` still owns that |
| App-close cancellation guard | `window.__evaCloseGuard` (set up by `useCloseGuard.ts`, mounted in `AppShell.tsx`) exposes `getRunning()`/`cancelAll()` for `build/main.js` to call via `webContents.executeJavaScript()` before a true quit (tray "Quit EVA" / in-app Quit button). Not IPC — `executeJavaScript` runs in the page's own JS context, reaching `window` directly even with `contextIsolation:true`. Backed by `GET /executions/running` (in-memory `ExecutionRegistry`, not the DB — a still-running execution has no `execution_metrics` row yet). Titlebar X is unaffected — it only hides, never kills anything, so it doesn't need the guard |
| No default provider/model | `sessionStore.ts`'s `defaultConfig` has no `provider`/`model` key — "not configured" is a real, honest first-run state, not a value to fake. `GET /session` replaces it with the real value on load. Sending/triggering/enhancing with none configured is blocked client-side (`MessageInput.tsx`'s `handleSubmit`/`handleDaemonTrigger`) or reactively on a `424 provider_not_configured` (`SystemPromptField.tsx`), both routed through the shared `ProviderRequiredModal.tsx` (`uiStore.providerRequiredOpen`) rather than a global redirect — a hard 401-style redirect would blow away an in-progress draft |
| `SystemPromptField`'s `showEnhance` | Only `true` in the Agent editor and Daemon editor (`ChatView.tsx`) — the compose-bar and sidebar conversation-prompt editors are separate bespoke `<textarea>`s that don't use this component at all, so flipping `showEnhance` there does nothing. If Enhance needs to reach those two, they need to be swapped onto `SystemPromptField` first, not just re-flagged |
| `ExecutionStatus` polling — terminal vs. non-terminal | `useProjectSync.ts` (and any future execution-status poller) must check against an explicit `TERMINAL_STATUSES` set (`completed`/`failed`/`cancelled`), never an explicit "keep polling" allowlist. Found live: a daemon run hit the step-limit gate and returned `awaiting_step_extension` — a real status (now in the `ExecutionStatus` union) that an allowlist-based check silently treated as "done," stopping the poll and reverting the UI while the backend execution was still open. Default unknown/future statuses to "still going," not "must be finished" |
| Project manual sync | `POST /projects/{id}/sync` (Section 83) re-triggers a project's auto-created sync daemon. `useProjectSync.ts` is the one shared trigger+poll hook — used per-instance in the project header (`ChatView.tsx`), but the sidebar project list (`WorkspacePanel.tsx`) uses one shared `useMutation` across the whole `.map()`'d list instead (a per-row hook would violate Rules of Hooks). Each button only reflects syncs it itself triggered — no cross-surface shared state, same limitation Pause/Resume/Archive already have |
| `openEventStream`'s event allowlist | `src/api/events.ts` passes a hardcoded array of event names to `addEventListener` per type — it is not a generic `onmessage` catch-all. A new SSE event type on the backend arrives as dead air on the wire until its name is added to that array, even if the type/handler exists everywhere else. Hit both `execution.failed` and the two new P-19 events this way — confirmed by reading the code, not assumed |
| Activity tab (Notifications drawer, P-19) | `GET /wakeups` (paused executions, actionable — Resume/Cancel) and `GET /executions/running` (best-effort "currently running," filtered to exclude rows already shown as paused) share the bell-icon drawer as a second tab, not a new nav-rail icon or a separate panel — kept alongside Notifications since both listen to the same `useEventStream` SSE connection, just patch different query caches (`['wakeups']` / `['executions-running']` vs. `notificationStore`). `RunningExecutionSummary` has no conversation title or active-tool field — Running rows are execution_mode + relative time only; `WakeupSummary` does carry `conversation_title`, so Paused rows are richer. Backend fixed a related root-cause bug same session — see `A-12` below |
| Conversation title-gen on narration-then-tool-call turns | Fixed backend-side (`A-12`, commit `0c34a49`) — a first turn that's mostly "I'll now call X" immediately followed by actually calling X used to produce a garbled title verbatim from that raw text. Not frontend's to fix (there's no good client-side heuristic for "this title is garbage"); found via the Activity tab surfacing a real `conversation_title` this way, reported with exact repro, fixed at the source rather than patched around in the UI |
| Daemon `kind` — `'system'` is never sent, not just usually | `DaemonEditView` (`ChatView.tsx`) omits `kind` from the save payload entirely whenever `existing?.kind === 'system'`, rather than relying on the backend's strip-on-save guard for it. System daemons (currently only a project's auto-created sync daemon) don't show the Standard/Supervisor toggle at all — a read-only badge instead. Existing pre-V6.38 projects' sync daemons are still `kind: "standard"`, never retroactively migrated — only daemons auto-created after the backend feature shipped come back `"system"`; don't assume every `project-sync-*` daemon you find in an old test account has the badge |
| MCP config name `__` validation | Purely a UX improvement, not a correctness fix — confirmed nothing in the frontend parses/splits MCP tool names on any delimiter (old `.` or new `__`), so the backend's delimiter change itself broke nothing. `MCPPanel.tsx`'s `canSave` gate and the Server Name field's inline error both check `form.name.includes('__')` client-side so a user finds out before the round-trip 422, not after |
| PII redaction is two independent surfaces, don't conflate them | `pii_redaction_enabled` (session toggle, `SessionPanel.tsx`) redacts PII out of the user's own chat message before it's stored/sent to the LLM. `redact_pii` (a `HookHandler` value, `HooksPanel.tsx`) is a separate PostToolUse hook that scrubs PII from *tool output* — same shape as the pre-existing `redact_env_vars` handler, auto-corrected to POST-only exactly like it. A user can have either on without the other; live-tested confirms the message toggle actually strips PII from the stored/reloaded message (not just the optimistic bubble, which briefly shows raw text before the round trip). Presidio's detection isn't exhaustive — a test SSN in plain `123-45-6789` form wasn't redacted while email/phone were, in the same message; that's backend detection behavior, not a frontend gap |
| `BcTogRow`'s optional `hint` prop | `SessionPanel.tsx`'s toggle-row primitive supports `desc` (always-visible one-liner) and now `hint` (an `Info` icon + native `title` tooltip for a longer explanation) — added for the PII redaction toggle, reusable for any future toggle whose `desc` alone isn't enough context. Don't reach for a bespoke tooltip component here — extend `hint` |
| Background processes live in `GET /executions/running`, not their own list | Section 90 rows are just `RunningExecutionSummary` entries with `execution_mode: "background_process"` plus `pid`/`log_path`/`command` — no separate endpoint. The Stop button in `ActivityTab.tsx`'s `RunningRow` is gated on `execution.pid != null` (never on `execution_mode`), so no other execution mode ever grows a stop primitive by accident. `process.stopped`/`process.crashed` SSE events are typed and allowlisted in `events.ts` and just invalidate `['executions-running']`; `process.crashed` is rarely seen live (it only fires from the backend's boot-time sweep), so the poll is the reliable path for that case. `execution_id` on these rows/events is the process id, and `conversation_id` may be `""` for a process started standalone — treat empty as "nothing to link to" |
| Tool results arrive wrapped: `{ok, result, metadata}` | `ToolCallBlock.result` is the backend's whole tool-result envelope, not the tool's own payload — the real payload is one level down at `result.result`, and `metadata.tool` is the *calling* tool's name, not the target's. Anything that reaches into a tool's output (e.g. `describeToolTargetName()` in `ToolCallCard.tsx`) must unwrap that first; the generic renderer pretty-prints nested objects as JSON rather than `String(v)`, which used to print `[object Object]` |
| `describe_tool` results are deliberately not shown | `ToolCallCard.tsx` renders only the inspected tool's name for `describe_tool` — its result carries the target tool's full internal description and JSON parameter schema, which is model-facing progressive-disclosure detail, not something a user should see. Don't "restore" the generic dump there |
| Naive-UTC `started_at` mis-parses off-UTC (fixed for daemon times and the Activity tab, 2026-12-01) | The backend sends timestamps like `2026-09-17T10:24:28.004265` with no `Z`, and `new Date(iso)` reads that as *local* time, so `relativeStarted()` in `ActivityTab.tsx` shows "5h ago" for a just-started process on an IST machine. Affects every `RunningRow`, not just background processes. `lib/serverTime.ts` now reads a time with no zone as UTC; `daemonFormat.formatRelativeTime` and the Activity tab's `relativeStarted` use it. Other places that call `new Date(iso)` on a backend time can use it too |
| MCP enable's `sync_error` vs. Sync button's `500` | `PUT /mcp/{id} {enabled: true}` (via `mcpApi.update()`) fails gracefully — 200 with `sync_error` set, surfaced as red text under the row in `MCPPanel.tsx` (`syncErrors` state, cleared on a successful re-sync). `POST /mcp/{id}/sync` does **not** have the same graceful handling — a genuinely broken command returns a real `500`, confirmed live. `syncServer`'s mutation has no `onError`, so a stale `sync_error` message is deliberately left in place rather than cleared on a failed retry — don't add an `onError` that clears it without also handling the 500 there |
| `mcpApi.update()` has its own 120s timeout | Overridden per-call, not global — a cold first `npx` install (e.g. enabling `playwright`) can take 20-60s and would otherwise hit the axios client's global 30s default. `toggleEnabled`'s `onError` refetches `['mcp']`/`['mcp-health']` regardless, so even a request that times out client-side but succeeds server-side self-corrects on the next fetch |
| `.env.production`'s `VITE_API_BASE` must stay relative | It's `/api`, not an absolute `http://127.0.0.1:8000` — `build/main.js`'s CSP (`connect-src 'self'`) blocks the absolute form outright, confirmed live via the renderer's own console, and it blocked *every* backend call from the renderer, not just one endpoint. `main.js`'s `serveFrontend()` already proxies `/api/*` to the backend same-origin; there's no reason for this to ever be absolute again |
| CDP relay: `targetId` must equal the real main-frame `frameId` | `build/cdpRelay.js`'s synthetic browser-level target — real Chrome always sets a page target's `targetId` equal to its own main frame's `frameId`, and Playwright's frame-tracking depends on that equality. A random UUID here passes the entire attach handshake (1 context, 1 page!) but breaks every navigation after that with "Frame has been detached" — confirmed live, the hardest bug in this feature to find. Fetched once via `Page.getFrameTree` at relay startup, never generated |
| CDP relay: real Playwright attaches via `Target.setAutoAttach`, not `Target.attachToTarget` | `connectOverCDP` relies on the browser proactively emitting `Target.attachedToTarget` in response to auto-attach being turned on — it does not call `attachToTarget` itself in practice. A relay that only reacts to the latter completes the handshake (misleadingly looks correct) but produces 0 pages. `attachSession()` in `cdpRelay.js` is called from both, idempotently |
| `ws`'s `WebSocketServer` binds asynchronously | `wss.address()` returns `null` until the `'listening'` event fires — reading it immediately after `new WebSocketServer(...)` is a race, not a guarantee. `startCdpRelay()` is `async` and awaits `'listening'` before reading the port, for exactly this reason |
| Preview pane is a flex sibling, not an overlay | `PreviewPanel.tsx`'s root is `flex: '1 1 0%'`, a normal sibling of `<main>` in `AppShell.tsx` (both `flex-1`) — a fixed/absolute-positioned version was tried first and visually covered the chat instead of sharing space with it. `<main>` needed `min-w-0` added for the split to actually work (a flex item won't shrink below its content's intrinsic width without it) |
| Preview pane content survives close/reopen — that's intentional | `closePreview()` in `main.js` only zeroes the `WebContentsView`'s bounds; it deliberately doesn't reset the loaded page, since the agent's session should persist across the user checking in and out. Don't "fix" this by reloading on close — the actual bug that shipped was the address bar not reflecting that persistence (fixed via `preview-url-changed` + `previewOpen()` returning the current URL), not the persistence itself |
| Preview pane is Electron-only, and can't be tested via this project's usual Browser-pane method | `window.electronAPI` is `undefined` in browser/dev-mode Vite testing (the method used for every other feature this project) — a `WebContentsView` is a native Electron construct with no web-page equivalent. Real testing needs the actual Electron shell (`npm start` in `build/`); `tests/electron/test_preview_relay.js` (using the real `playwright` npm package's `_electron.launch()`) is the automated substitute (run `node tests/electron/test_preview_relay.js` from the repo root; it needs `npm ci` in `build/`, a built Electron app there, the backend on port 8000 and a fresh `frontend/dist`), and it deliberately proves the relay against a wholly separate Playwright connection, not just the one that built it |
| Unreachable-backend errors: reuse `setWorkerDown`/`ErrorBlock`, don't invent new UI | `src/lib/errors.ts`'s `isUnreachableError(e)` is true only for `status: undefined`/`502`/`503`/`504` — a real `400`/`422`/`500` response means the server answered and is never treated as "unreachable." Every mutation `onError` that only branched on specific known status codes (send, resend, tool approve/reject, plan decide) needs an explicit fallback branch for the unhandled case, or a connection failure silently does nothing — this was the exact bug (Section 95). The fallback should call the existing `setWorkerDown(true)` (`chatStore`, rendered as `WorkerDownBanner` in `AppShell.tsx`) and add an error block using the existing `ErrorBlock`/Retry UI, not a new component |
| `messagesLoadError` vs. `EmptyState` | `chatStore.messagesLoadError` distinguishes a real conversation whose messages failed to load (show the error + Retry, title still visible) from a genuinely empty/new chat (show `EmptyState`) — before this, both looked identical, which was the reported bug. Set via `src/hooks/useLoadConversationMessages.ts`, the one shared load path used by both `ChatTab.tsx`'s conversation select and `ChatView.tsx`'s Retry button — don't reimplement the load logic a second time, extend the hook |
| Simulating a dropped connection: patch `XMLHttpRequest`, not `window.fetch` | Axios uses `XMLHttpRequest` in the browser by default — patching `window.fetch` to test a network-failure path does nothing. Patch `XMLHttpRequest.prototype.open`/`.send` and dispatch a `ProgressEvent('error')` on `.send()` instead |
| `react-hooks/purity` and `Date.now()` in render | Calling `Date.now()` directly in a component's own render body (even hoisted to a local `const`) is flagged; the same call inside a separate module-level helper function is not. `ChatTab.tsx`'s `dateGroup()`/`relativeDate()`/`daysSince()` all call `Date.now()` internally and are never flagged — follow that pattern instead of an `eslint-disable` |
| Selectors filter on `chat_ready`, never `is_configured` | A provider can hold a key yet be unable to chat (DeepSeek once failed with "Unknown provider" despite a key). `GET /providers/list` items carry `chat_ready`; the session primary, agent editor, daemon editor and fallback rows all offer only `chat_ready` providers, built through `src/lib/providers.ts` (`chatReadyProviderOptions` / `modelOptions`) — extend that helper rather than re-deriving the filter in a fifth picker. The provider list is backend-owned and has changed (Azure/Bedrock/Cohere/Perplexity removed, 11 added): never hardcode provider ids or a provider count in the UI |
| A saved choice that is no longer offered must stay visible | `SearchableSelect` renders its placeholder whenever `value` matches no option, so a saved primary/agent/fallback provider or model that stopped being offered (key removed, provider dropped, model no longer agent-usable) would look like "nothing selected" while the saved value is still sent. The `lib/providers.ts` helpers keep it in the option list flagged "⚠ unavailable"; `modelOptions()` takes a `loaded` flag so models don't flash as unavailable while their list is still fetching |
| Models: always `agent_usable_only=true`; `supports_tool_calls: null` means unknown | `providersApi.getModels()` sends the filter itself, hiding models the agent loop can't drive (e.g. Groq's whisper/orpheus audio models). `null` is "no capability data", shown as an "unverified" badge — not "can't call tools". Model ids are the **bare** form and are sent back unchanged; the backend adds any routing prefix |
| Removing an API key affects every EVA account on the machine | `DELETE /secrets/{provider}` removes the key from the OS credential store, which is shared by all accounts — and does **not** revoke it at the provider. The Remove key confirm in `AccountTabContent.tsx` says both. When testing, only ever remove a throwaway fake key on an unconfigured provider; the API Keys dropdown defaults to the first provider (Groq), whose Remove button is live |
| Known bug: attachment upload errors never show their message | `MessageInput.tsx`'s upload `catch` reads `err.response.status` / `err.response.data.detail`, but `client.ts`'s interceptor already flattens errors to `{status, detail}` — there is no `response`, so the 422/409 messages never appear (always "Upload failed — try again"). Read `err.status` / `err.detail` instead. Unfixed as of 2026-10-22 |
| Provider refusals have an object `detail` | Saves return `{code: 'EVA_PROVIDER_NOT_USABLE', field, reason, message}` and `POST /chat` returns `{error_code: 'provider_not_usable', reason, provider, model, message}`; `client.ts` passes `detail` through as-is. Use `parseProviderError()` / `extractErrorDetail()` (`lib/errors.ts`), which understand both — a caller that only handles string/array `detail` silently loses the server's explanation. `field` (`provider` / `model` / `fallback_chain[i].provider`) says which control the message belongs on |
| A refused `POST /chat` queued nothing — roll back, don't Retry | `MessageInput.tsx` removes the optimistic bubble and restores the draft on a provider refusal. The Section 95 error-block-plus-Retry pattern is right for *failures after acceptance* (network, 5xx) but wrong here: retrying without fixing the provider just fails again |
| New user events need adding to `openEventStream`'s allowlist | Same trap as before: `provider.fallback_promoted` never arrives until it is in `src/api/events.ts`'s array. It has `execution_id` + `summary` but no `conversation_id`, and can arrive before the assistant message starts — `chatStore.providerPromotion` is keyed by execution id for that reason, not reset per turn |
| Token fields overlap — never add them together | `total_tokens` = prompt + completion. `reasoning_tokens` is a **subset of completion** and `cached_tokens` is a **subset of prompt**. Summing prompt + completion + reasoning (as `DaemonRunHistoryTab.tsx` did) or drawing reasoning as its own slice next to the whole completion (as the project Tokens donut did) double-counts. Show cached as a "N of M prompt" line, not another slice |
| Cost `null` = unknown, not zero | `computed_cost_usd` is `null` for subscription (Ollama Cloud), local and unpriced models. An aggregate with `cost_is_partial: true` is a lower bound, so Analytics shows "$x+" with a hover explanation rather than a bare total. Don't render `null` as "$0.00" |
| Errors from `client.ts` are flat `{status, detail}` — there is no `.response` | The response interceptor rejects with `{code, detail, status}` (see `APIError`), not an AxiosError. Code that reads `err.response.status` / `err.response.data.detail` silently gets `undefined` and falls through to its generic branch — this hid every attachment 422/409 and the Knowledge tab's 415 message for months. Read `err.status` / `err.detail` (or `extractErrorDetail()`). Every instance is now fixed (the last two, `HooksPanel.tsx` and `ChangePasswordModal.tsx`, on 2026-10-22) — `grep -rn "\.response\b" src` should only hit `client.ts` itself |
| Very large project file listings need a longer timeout | `GET /projects/{id}/files` at the server's 50 000-file ceiling takes 33–40 s and returns ~14 MB, longer than `client.ts`'s global 30 s timeout — the request aborted and the Files tab ended up empty, so the "truncated" banner could never show. `projectsApi.listFiles()` overrides to 120 s per call (same as `mcpApi.update()`); keep that override if the call is ever touched |
| Locked-PDF wording: match the substring, show the rest verbatim | `friendlyUploadError()` (`lib/errors.ts`) rewrites only text containing `password-protected` (pypdf's wording, bare on ingest jobs, inside "PDF extraction failed: …" on attachments). Everything else, including corrupt-PDF messages, is shown as the server wrote it — the exact strings beyond that substring are not a contract. The attachment error renders only inside the attach popup |
| Every multipart upload must override `Content-Type` | `client.ts`'s instance default is `application/json`. A `FormData` post that doesn't pass `headers: { 'Content-Type': 'multipart/form-data' }` can't be parsed by the server and answers a bare 422 "Request validation failed". `hooksApi.uploadScript()` / `updateScript()` lacked it, so the Hooks → Script Library upload had never worked — hidden because the error handler read `err.response` (see the row above). Every other upload (`attachments.ts`, `projects.ts`, `rag.ts`, `skills.ts`) sets it; copy that for any new one |
| Never declare a component inside another component | `ChangePasswordModal.tsx` once defined `PwdField` inside its own body: every render created a new component type, so React remounted each input per keystroke and focus dropped after one character (pasting worked, typing didn't). Declare components at module level and pass what they need as props. Only `SecLabel` in `ExecutionFooter.tsx` is still nested — static text, so harmless — but don't copy it for anything with an input |
| Fonts are self-hosted — no CDN, and the CSP depends on it | `src/fonts.ts` imports the static `@fontsource/inter` (300–700) and `@fontsource/jetbrains-mono` (400, 500) CSS, the combined per-weight files (`400.css`), which carry a `unicode-range` per subset, so the browser fetches latin / latin-ext / cyrillic / greek / vietnamese files only when the text needs them (the per-subset `latin-400.css` files have no `unicode-range` and make it fetch every subset up front, so don't import those); the `.woff` fallbacks are stripped at build time by `dropWoffFallback` in `vite.config.ts` because Chromium only ever loads the `.woff2`; the packages are SIL OFL 1.1. The static (not `-variable`) packages keep the family names `'Inter'` and `'JetBrains Mono'`, so no inline `fontFamily` needed editing. The packaged app's CSP (`build/main.js`) allows only `font-src 'self' data:` and `style-src 'self' 'unsafe-inline'`, so adding any Google Fonts / CDN font or stylesheet again will be silently blocked in the installed app even though it works under `npm run dev`, which has no CSP. Import fonts from TypeScript, not a CSS `@import`, which conflicts with Tailwind's ordering. |
| Edition-specific wording lives in `src/lib/brand.ts` | The logo alt text, the edition badge and footer label, the optional product tagline, and the legal notice in `WelcomePanel.tsx` all come from the `BRAND` object in `src/lib/brand.ts`; don't write branded wording inline in a component. |
| `npm run lint` must stay at 0 errors | It exits 0 today (0 errors, 30 warnings), so a CI lint step is green; don't add errors. Two rules are warnings on purpose, set in `eslint.config.js` with the reasoning: `react-hooks/set-state-in-effect` (16 existing effects; a strict compiler-oriented rule, refactor them one at a time with tests rather than in bulk) and `react-refresh/only-export-components` (only affects dev-server fast refresh). A leading underscore (`_x`) marks an intentionally unused argument, variable or rest-destructured field and is ignored by `no-unused-vars`. The `react-hooks/rules-of-hooks` and `react-hooks/static-components` rules stay errors: they catch real bugs (a hook called after an early return crashes when a list item changes kind; a component declared inside another remounts its inputs on every keystroke). |
| `keep_alive_on_app_shutdown` — session-scoped by default | Background-process rows (`RunningExecutionSummary`) carry this flag, default `false` — the process is meant to be killed on app quit unless pinned. `ActivityTab.tsx`'s pin button (`processesApi.setKeepAlive()` → `PATCH /processes/{id}/keep-alive`) only sets the DB flag; nothing on the frontend enforces it, since app-quit cleanup is Electron/`build`-repo scope (Section 97 — a `POST /internal/shutdown` call from `stopBackend()`), not this repo. Don't assume pinning a process here has any real effect until that half ships |
| Testing a background process without a real agent turn | `ShellExecutor.start_background()` (same primitive the `background_process` LLM tool calls) can be invoked directly, in-process, against the live server's own `eva.db` — see `tests/test_background_process_live.py` for the pattern. Useful for exercising `GET /executions/running`/`POST /processes/{id}/stop`/the keep-alive toggle live without needing a configured provider or a real agent conversation |
| PEV step-skip (A-21): `skipped` is neither success nor failure | `PlanTraceCard.tsx` renders a `skipped` step with the neutral `SkipForward` icon and a struck-through, dimmed title — deliberately not green or red. The backend never folds skipped into `steps_completed`, so the summary counts them separately ("Completed plan · 2/4 steps · 2 skipped"); don't add them back into the completed total. The reason text is just the existing `verification_summary`. The final step of a plan is never skipped — confirmed live. Unlike `pii_redaction_enabled`, `pev_lookahead_skip_enabled` defaults to **true** (opt-out), so `SessionPanel.tsx` reads it as `?? true`, not `?? false` |











---

## Build

```bash
npm run dev            # dev server (HMR) at localhost:5173
npm run build          # production build → dist/
npm run type-check     # tsc --noEmit
npm run lint           # ESLint
```

### Dev vs production API routing

In dev, Vite proxies `/api` → `http://127.0.0.1:8000` (configured in `vite.config.ts`). This proxy is gone in the production bundle.

For the **Electron build**, `.env.production` bakes `VITE_API_BASE=http://127.0.0.1:8000` into the bundle at build time, so the frontend calls the backend directly without any proxy. The constant in `src/lib/constants.ts`:

```ts
export const API_BASE = import.meta.env.VITE_API_BASE ?? '/api'
// dev:  falls back to '/api' (Vite proxy rewrites to http://127.0.0.1:8000)
// prod: baked as 'http://127.0.0.1:8000' from .env.production
```

`.env.production` is committed — it contains no secrets, only the localhost backend address.

---

## Session Notes

