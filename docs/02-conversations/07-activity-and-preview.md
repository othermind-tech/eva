# Activity, Alerts and the Preview Pane

Some of what EVA does doesn't fit inside a single chat reply. A task can pause itself and pick up later, a dev server can keep running after the conversation moves on, a daemon can be working while you're in a different chat, and EVA sometimes needs you to decide something. The **right-hand panel** is where you see and steer all of that.

---

## The right-hand panel

The panel opens on the right of the conversation and has four tabs, each with a count when something needs your attention:

| Tab | What it shows |
|-----|---------------|
| **Run** | The live checklist and the helpers of the current run — see [below](#the-run-tab) |
| **Alerts** | Things that need your attention or a decision |
| **Notifications** | The history of things that happened |
| **Activity** | What is running or paused right now |

Open it from the buttons at the right of the top bar: **Run** (shown when a chat has a checklist or helpers), the **alerts** chip, and the **bell** for Notifications and Activity. The **Preview** button shares the same slot. The panel slides over the conversation on narrower windows, and the **×** closes it.

### Alerts

An alert is something EVA can't continue without you, or that you should know about now. A new alert first appears as a card for a few seconds, then stays in the **Alerts** tab until the cause is gone or you have decided. Examples:

- A chat or a daemon is **waiting for your approval**, or is asking you a question — with a **Review** button that opens it.
- The **step limit** was reached — **Stop here**, **Allow more** or **Keep going for this task**.
- Your disk is **nearly full** — a lasting red card with **Open storage**.
- A provider needs credit, or a key is missing — with a button that opens the right Settings page.
- A chat has a **message waiting** from a parent or child chat.
- The backend isn't reachable — a locked card that clears itself when EVA reconnects.

Things that *wait for you* also raise a **Windows notification** when EVA isn't the window in front, so a paused run doesn't sit unnoticed.

### Notifications

The history, newest first: a daemon run finished, a run failed, a trash clean-up happened. Filter by **All**, **Problems**, **Daemons** or **Runs**; recent items are under **Last 24 hours** and older ones under **Earlier**. **Dismiss** removes one, **Clear all** removes the list.

---

## The Activity tab

**Activity** is what is happening *right now*. It updates live. It has two sections, **Paused** and **Running**; when both are empty it reads *Nothing running or paused right now*.

### Paused

A paused task is one that stopped itself on purpose to resume later — for example, waiting twenty minutes before checking a build, or waiting for a background daemon to finish. See [Background work](../03-tools/01-what-are-tools.md#background-work) for how EVA does this.

Each paused row shows:

- the **conversation** the task belongs to,
- the **reason** EVA gave for pausing, and
- when it will continue — a wake-up time, or *waiting on* the daemon it's watching along with that daemon's state. If EVA can't tell whether the thing it's waiting on has finished (after a restart, for example), the row says *check manually*.

Two actions are available:

- **Resume now** — continue right away instead of waiting.
- **Cancel** — drop the pause; the task will not continue. If it was waiting on a background daemon, that daemon keeps running — stop it separately.

Paused tasks are saved, so they survive EVA restarting.

### Running

Every task currently in progress, across all your conversations, appears here with when it started. Each row is labelled by kind:

| Label | What it is |
|-------|-----------|
| Chat execution | A normal reply being generated |
| Plan & Execute | A multi-step [PEV](../04-plan-execute-verify/01-what-is-pev.md) run |
| Daemon run | A [daemon](../09-daemons/01-what-are-daemons.md) currently executing |
| Background subagent | A subagent EVA started to work on its own while it carries on |
| Background process | A program EVA started and left running, such as a dev server |

A row that is **waiting for your answer** — a daemon asking for approval, or a helper with a question — says so and has a **Review** button.

**Background processes** show the command that started them (hover for the full text), a **Stop** button, and a **pin** button. Stop shuts the process down along with anything it started. Background processes keep running after the task that started them ends, so a dev server stays available for you to open — but they don't outlive EVA itself: by default, quitting EVA stops every background process along with it. To keep one running after you close EVA — a server you want to leave up overnight, say — click its pin button (*Keep running after EVA closes*) before you quit; a pinned process survives, and everything else is stopped as EVA closes. Any process still running after several hours is stopped automatically regardless of pin state.

The other kinds don't have a Stop button here: stop a chat or plan with the **Stop** button by the message box, and a daemon from **Capabilities → Daemons**.

The same list is what EVA checks when you quit the app; see [Quitting EVA](../01-introduction/01-getting-started.md#quitting-eva).

---

## The Run tab

While EVA works on a multi-step task, the **Run** tab shows how far it is:

- **Progress** — EVA's checklist for the run (or **Plan**, for a plan run): its state (*Working*, *Done*, *Stopped*, *Finished*), "N of M", a progress bar and each item. Every item has an icon and, when it isn't obvious, a word — *failed*, *not finished*, *skipped*, *dropped* (struck through) — so colour never carries the meaning alone.
- **Subagents** — one row for each helper EVA delegated work to: the agent, its model, how long it has run, and its state. Open a row to read that helper's thread: what it said, the tools it called, and its own checklist. **Active** helpers (running now, anywhere in this chat) come first with a **Stop** button, then **This run**, then **Earlier**.

A strip above the message box also shows the current step ("3 of 5") while the run works. See [Subagents](../08-subagents/01-what-are-subagents.md#watching-and-stopping-helpers) for stopping a helper.

---

## The Preview pane

The Preview pane is a web browser inside EVA. It has two uses: looking at something yourself, and watching the agent work.

> **Desktop app only.** The Preview pane needs the EVA desktop app. In a browser-based build it shows a message saying so instead of a page.

### Opening it

Click **Preview** (the panel button in the top bar). The pane opens in the right-hand panel, so you can read the chat and see the page together. Click it again, or the **×**, to close it.

At the top is an address bar. Type an address — `localhost:3000` is the suggested example — and press **Enter** or click the arrow. The bar follows the page as it navigates, so it always shows where the pane actually is.

### Watching the agent work

This is what the pane is really for. With the [Playwright browser MCP](../12-mcp/01-what-are-mcp-servers.md#default-mcp-browser-automation) turned on, the agent's browser tools drive *this* pane instead of opening a separate window. You watch it navigate, click, type and reload in real time — and can see for yourself what it's testing.

A typical request: *"Build a small to-do app, run it, and check it in the browser."* EVA writes the app, starts a dev server as a [background process](../03-tools/01-what-are-tools.md#background-work), opens the page in the pane, reads the browser console for errors, fixes what it finds, reloads to confirm, and stops the server.

Opening or closing the pane re-points the browser tools automatically. With the pane closed, the agent's browser opens as its own window instead.

### Screenshots in the chat

When the agent takes a screenshot, a small **thumbnail** appears in the conversation under that tool call. Click it to open the Preview pane.

### Good to know

- **It's private.** The pane uses its own temporary browser session. It doesn't share cookies, logins or history with EVA itself or with your regular browser, and nothing it stores outlives the session.
- **Closing keeps your place.** Closing the pane hides it without discarding the page, so reopening shows where you left off, with the address bar to match — and the agent's browser session carries on undisturbed.
- **One page at a time.** The pane shows a single page. A link that opens a new tab or popup window isn't shown in it.

---

> **Next:** [Rewind, fork and summarize](08-rewind-fork-and-summarize.md) — stepping back, branching and condensing a conversation.
