# Rewind, Fork and Summarize

Conversations with an agent rarely go in a straight line. EVA lets you step back, branch off, or condense — without losing the original.

Every message **you sent** has a **⋯ menu** (next to copy and edit) with three actions. They work on the turn that starts at that message, which is why they are on your messages and not on EVA's replies.

| Action | What it does |
|--------|--------------|
| **Rewind to before this message** | Goes back to just before the message, removing it and everything after. Can also put back the files and other changes EVA made |
| **Fork from here** | Starts a new conversation containing everything up to the end of that message's turn. The original is unchanged |
| **Summarize from here** | Condenses the conversation from that message onward into a summary the model reads instead. Nothing is removed |

---

## Rewind

Choosing **Rewind to before this message** opens a **Rewind conversation** dialog. It is filled in from a preview and **changes nothing until you press Rewind**.

### What to restore

If EVA made changes after that point that can be put back, you choose between three modes. If it made none, there is no choice — it is a plain conversation rewind.

| Mode | Result |
|------|--------|
| **Restore conversation and changes** *(default)* | Goes back to this point. Later messages are removed, and the files and other changes EVA made after it are put back as they were |
| **Restore conversation only** | Later messages are removed; files and other changes stay as they are now. EVA is told which changes are still in place |
| **Restore changes only** | Files and other changes EVA made after this point are put back; the conversation stays as it is. EVA is told the changes were undone |

### What the dialog lists

- **Will be removed** — this message and everything after it, with EVA's answers.
- **Will be put back** — files (restored, deleted if EVA created them, or removed if it created a folder), and other changes: daemons, agent definitions, memory entries, scheduled wake-ups, background processes and indexed documents that EVA created or changed. Shell commands are counted.
- **Changed since EVA last wrote them** — a file that you, or something else, changed after EVA's last edit. These are ticked by default; EVA takes a **safety copy** of what the file holds now before putting the old version back. Untick a file to leave it as it is.
- **Not restored** — what EVA can't put back: protected files (shown by name only), files over the size limit (50 MB each by default), and files whose restore point is no longer available.
- **Cannot be undone** — actions with effects outside your computer, such as an email, a git commit or a call to an external service. They are listed so you know about them.

**What learned facts do.** If EVA remembered facts about you during the turns you rewind, the dialog asks whether to **delete** or **keep** them. Tick **Always do this** to set it as your default, or choose later under **Settings → Memory → Rewind**.

### After a rewind

The conversation reloads, the message you rewound to goes back into the message box so you can change it and send again, and a bar says **Rewound** with an **Undo** button.

**Undo** is available until you send the next message. It puts back the messages, the files (using the safety copy), the changes EVA had undone, and the facts that were deleted.

### Edit and retry

**Editing** a message you sent, or **retrying** a reply, removes the turn that followed and runs it again. By default this keeps the changes EVA made in the removed turn. When that turn made changes EVA can put back, an extra checkbox — **Also undo the N changes EVA made after this message** — appears under the edit box (off by default).

---

## How EVA can put files back

Before a file tool changes a file, EVA saves what it held — once per turn for each path. These **restore points** are kept as long as the conversation is. Some things are never saved or restored:

- **Protected files** — never copied (see [Approvals](04-approvals.md#protected-files)).
- **Files over the size limit**, or once a conversation's restore store is full (1 GB by default).
- **A shell command's effects.** EVA compares the conversation's folder and the project folder before and after a shell command. A file that the shell command overwrote can only be put back if it was first saved by a file tool; otherwise it is listed under **Not restored**. Effects outside those folders — an installed program, a download elsewhere — are not tracked, though every shell command is listed.
- **Stopping a background process, git commands and calls to MCP tools** are listed but not undone.

A conversation from before the conversation record existed can be read but not rewound: the dialog says so.

---

## Fork from here

**Fork from here** creates a new conversation with the record up to the end of that message's turn, in the same project and with the same instructions and a derived title. The original is untouched, and a note tells you so.

- The fork doesn't copy restore points. Changes made in the original are marked as inherited, so a rewind in the fork never undoes the original's work.
- Subagent threads aren't copied, and daemons and agent definitions (which belong to your account, not a conversation) are not copied either.

Use a fork to try a different approach from a decision point while keeping the first one intact.

---

## Summarize from here

**Summarize from here** replaces what the model reads from that message onward with a summary. Everything before it stays word for word. **Nothing is removed**: every message stays in the list and in the record, no files change, and the summary appears as a collapsed row — **Summary from here · covers N messages** — that you can open to read.

- A rewind or edit **before** the summary removes it; a rewind **after** it keeps it, and **Undo** brings it back. A fork that includes it keeps it.
- A part of the conversation that automatic compression has already summarised can't be summarised again.

This is the manual version of [automatic compression](06-long-conversations.md): use it when a long detour is over and you want EVA to carry forward only the conclusions.

---

> **Next:** [What are Tools?](../03-tools/01-what-are-tools.md) — how EVA interacts with your machine, the web, and external services.
