# Conversation History

Every conversation you have with EVA is saved automatically. Conversations do not expire, and nothing is deleted unless you choose to delete it (or move it to the trash through cleanup — see [Storage and cleanup](../14-analytics/02-storage-and-cleanup.md)).

Your conversations are kept as a **record** on your computer: each message, each tool call and its result, each plan and approval, in the order they happened. When you reopen a conversation, EVA rebuilds the screen from that record, so a reload reads the way the live view did — the plan, the tool cards, the questions it asked and what you answered. A few things are shown more quietly on reload: reasoning is collapsed, and approvals appear as one-line notes.

---

## Finding past conversations

The **Chat** list in the sidebar groups your conversations by recent activity — **Today**, **Yesterday**, **Last 7 days** and **Older**. A search box (**Search chats**) filters by title as you type, and the filter button next to it narrows the list further:

- **Last activity** — All time, Last 24h, Last 3 days, Last 7 days, Last 30 days
- **Sort by** — Recent first, A → Z, or Created

Conversations linked to a project appear under that project rather than in the main list. Switch the sidebar to **Projects**, open the project, and choose **Conversations**.

---

## Exporting

Any conversation can be exported from its **⋯ menu** (top bar or sidebar row) → **Export as JSON / Markdown / text**:

**JSON** — the complete structured record: every message, timestamp, tool call input and result, and execution metadata. Use this for archiving, feeding into other tools programmatically, or when you want a full audit trail of what EVA did and how.

**Markdown** — a clean, readable version of the conversation with formatting intact. Good for sharing with others, dropping into a knowledge base, or publishing as a document.

**Text** — plain prose with no markup. Useful when you need only the words, without any structure.

---

## Organising

**Renaming** — EVA generates a title from the content of your first message. Click the title in the top bar, or choose **Rename** in the ⋯ menu. Clear names make conversations easier to find in long-running work.

**Moving to a project** — **Move to project…** in the ⋯ menu links a standalone conversation to an active project at any time. Once linked, the conversation gains access to the project's context and appears under the project's Conversations. Files EVA created in the chat move into the project's folder with it, and nothing is overwritten (a file with the same name is kept as `name (2)`).

---

## Going back in a conversation

You can step back in a conversation without losing it. Each message you sent has a **⋯ menu** with **Rewind to before this message**, **Fork from here** and **Summarize from here**, covered in [Rewind, fork and summarize](08-rewind-fork-and-summarize.md). You can also **edit** a message you sent, or **retry** a reply: both remove the turn that followed and run it again.

---

## Deleting

Delete a conversation from its **⋯ menu** or from the sidebar. A dialog says **This cannot be undone**: the conversation, its record and its working files are removed.

- If the conversation used files in your library that nothing else uses, the dialog lists them so you can remove them too (unticked to start with). See [the file library](02-context-and-attachments.md#the-file-library).
- If the conversation started other chats from suggested tasks, you can tick **Also remove the chat it started**; those go to the trash for 7 days.
- Conversations that are still running a response are not removed.

If there is any chance you will want to refer back to a conversation, export it before deleting.

> **Older conversations.** Conversations from before the record existed are converted automatically the first time the new version starts. EVA checks each converted conversation against the original before relying on it. A converted conversation doesn't have the reasoning, the model name or the token counts that the old format never saved.

---

> **Next:** [Long Conversations](06-long-conversations.md) — how EVA handles conversations that grow beyond the model's context window.
