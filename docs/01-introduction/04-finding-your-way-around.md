# Finding Your Way Around

A one-page tour of where things are in EVA. The app is organised around a **sidebar** on the left, a **top bar** over the conversation, a **message box** at the bottom, and a **right-hand panel** that opens when you need it.

---

## The sidebar

- **EVA logo** (top) — opens the welcome page: what EVA is, release notes and documentation.
- **Chat | Projects** — switches the list below between your conversations and your projects.
- **New chat** / **New project**, a **search** box and a **filter** button for the list.
- **The list** — in Chat mode, conversations grouped by *Today*, *Yesterday*, *Last 7 days* and *Older*. In Projects mode, projects grouped *Active*, *Paused* and *Archived*; open a project to see its sections.
- **Account menu** (bottom) — your name, with a ring and dot that show whether EVA's engine is connected: green is ready, amber is connecting, red is unreachable.

The sidebar can be hidden with the button at its top. On narrow windows it becomes a drawer that opens from the **menu** button in the top bar.

### The account menu

| Item | Opens |
|------|-------|
| **Settings** | The Settings window — see below |
| **Capabilities** | The page for tools, MCP servers, skills, sub-agents, daemons, scripts, hooks, memory and the knowledge base |
| **File library** | Every file you've added to chats, and where each is used |
| **Storage and cleanup** | What EVA stores on your computer, and tools to clear it |
| **Documentation** | These pages |
| **What's new** | Release notes for your version |
| *Update* | Appears when a new version is ready to install |
| **Log out** | Signs you out |

---

## The title bar

EVA draws its own title bar across the top of the window, with the usual minimize, maximize and close buttons. The **×** *quits* EVA (after asking, if something is still running) — it doesn't just hide the window. See [Quitting EVA](01-getting-started.md#quitting-eva).

---

## The top bar

From left to right:

- **Chat title** — click it to rename the chat. Beside it, the project the chat belongs to (if any) and the **⋯ chat actions** menu: *Rename*, *Instructions for this chat*, *Move to project…*, *Export* and *Delete*.
- **Balance chip** — your remaining credit, for the providers that report it (DeepSeek, Moonshot/Kimi and Ollama Cloud).
- **Alerts** chip — something needs your attention.
- **Run** — appears when a chat has a checklist or helpers; opens the Run tab.
- **Preview** — shows or hides the built-in browser.
- **Bell** — Notifications and Activity.

On a Capabilities page, a **back arrow** returns you to the chat.

---

## The message box

Below the conversation:

- **Attach** (paperclip) — *Upload File* (PDF, DOCX, TXT, MD and similar), *Upload Image* (if the current model supports images), *Reference Conversation* and *Reference Execution* to bring in earlier work. See [Context & Attachments](../02-conversations/02-context-and-attachments.md).
- **Instructions** — opens instructions for this chat (its own system prompt).
- **Reasoning** — how much the model thinks, when the model supports it.
- **Model chip** — the provider and model for this chat.
- **Modes button** — agent mode (*Auto*, *Chat*, *Plan*), tool approval (*Auto*, *Ask*, *Trust*) and skill mode (*Auto*, *On*, *Off*) for this chat. Settings uses the same names.
- **Send** (Enter) — **Shift+Enter** starts a new line. While EVA works the button becomes **Stop**.

Cards from EVA — an approval, a question, a suggested task — appear in the conversation itself, labelled **Needs your input** when they wait for you.

---

## The right-hand panel

Four tabs: **Run** (checklist and helpers), **Alerts**, **Notifications** and **Activity** (what is running or paused). **Preview**, the built-in browser, shares the same space. See [Activity, Alerts and the Preview Pane](../02-conversations/07-activity-and-preview.md).

---

## Settings

Open **account menu → Settings**. Pages: **Account**, **Usage and cost**, **Appearance**, **Models and providers**, **API keys**, **Behaviour**, **Permissions and safety**, **Memory**, **About** (version, release notes, documentation, and — in the Windows app — **Start EVA when I sign in**). Search for a setting by name in the box at the top. Changes save automatically.

**Appearance** lets you choose a **Theme** (System, Dark or Light), an **Accent colour**, **Density** (compact, normal or comfortable) and **Text size**. These apply to this computer only.

---

## Capabilities

**Account menu → Capabilities** opens a page with a list on the left:

| Entry | What it is |
|-------|-----------|
| **Tools** | Every tool EVA can use; custom and MCP tools can be switched on and off — see [Controlling Tool Access](../03-tools/02-enabling-disabling-tools.md) |
| **MCP servers** | External tools connected over the open MCP protocol — [MCP Servers](../12-mcp/01-what-are-mcp-servers.md) |
| **Skills** | Reusable instruction bundles — [Skills](../10-skills/01-what-are-skills.md) |
| **Sub-agents** | Specialist agents — [Subagents](../08-subagents/01-what-are-subagents.md) |
| **Daemons** | Background agents that run on a schedule or a trigger — [Daemons](../09-daemons/01-what-are-daemons.md) |
| **Scripts** | Saved scripts that script-mode daemons run |
| **Hooks** | Scripts that run around tool calls — [Hooks](../11-hooks/01-what-are-hooks.md) |
| **Memory** | What EVA knows about you, and its working notes — [Memory](../06-memory/01-how-eva-remembers-you.md) |
| **Knowledge base** | Documents EVA can search — [Knowledge Base](../07-rag/01-knowledge-base.md) |

---

## Projects

Switch the sidebar to **Projects** and open one to see its sections: **Overview**, **Conversations**, **Tasks**, **Files**, **Knowledge**, **Agents**, **Daemons**, **MCP**, **Errors**, **Journal** and **Policies**. See [Projects](../05-projects/01-what-are-projects.md).

---

## Keyboard

EVA has few shortcuts: **Enter** sends a message, **Shift+Enter** starts a new line, **Esc** closes a dialog, and **Ctrl+Enter** answers a card (**Allow once**, **Next**/**Submit**). There are no global shortcuts and no command palette.

---

> **Next:** [What is EVA?](02-what-is-eva.md) — what EVA is, how it differs from a chat app, and what it can do.
