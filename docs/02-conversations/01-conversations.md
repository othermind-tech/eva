# Conversations

A conversation in EVA is a persistent, accumulating dialogue. Every message you send is answered in the context of everything that came before — previous questions, EVA's responses, decisions made, tools called, and documents shared. This means follow-up questions work naturally, work builds on itself, and you never have to re-explain what was already established.

This is different from tools that treat every message as an independent request. In EVA, a conversation has memory within the thread.

---

## How context accumulates

As a conversation grows, EVA has access to its complete history. If you spend several messages exploring a problem — trying different approaches, ruling things out, refining the goal — EVA's next response reflects that entire arc. Phrases like "do the same for the other file", "actually, try a different approach", or "why did you choose that?" work because EVA knows what "the other file" and "that" refer to.

There is no fixed limit on how long a conversation can be. When a conversation grows long enough to approach the model's context window, EVA automatically compresses the earlier portion into a structured summary and continues without interruption — nothing is lost. See [Long Conversations](06-long-conversations.md) for how this works.

---

## Standalone conversations vs project conversations

A standalone conversation is self-contained. It knows only what has been said within its own thread.

A conversation linked to a project gains access to the project's accumulated context on top of its own history — the project's goals, background documents, rules, and the knowledge that has built up across all previous work in that project. This is the difference between asking EVA a general question and asking an EVA that has been working inside your codebase, campaign, or research area for weeks.

Conversations can be moved into a project at any time. Once linked, the project's context becomes available from the next message onward.

---

## Starting fresh

Every new conversation begins with a clean slate. If you want EVA to carry context from a previous conversation into a new one, you can reference the earlier thread explicitly — covered in [Context & Attachments](02-context-and-attachments.md).

---

## Per-conversation system prompt

Each conversation in EVA can have its own **system prompt** — a set of instructions that defines how EVA should behave within that specific thread. In the app it is called **Instructions for this chat**. This is distinct from tools like ChatGPT or Perplexity, where a system prompt (if it exists at all) is a global setting that applies to everything. In EVA, every conversation can have its own.

Open it from the chat's **⋯ menu** in the top bar (**Chat actions → Instructions for this chat**), or from the **Instructions** chip by the message box (that box also has an **Enhance** button that can polish what you wrote). Instructions set the stage before EVA reads your first message: the tone it should take, the persona it should adopt, the constraints it must respect, or the focus it should maintain throughout. They stay in effect for the entire conversation and can be updated at any time.

> *A conversation used for drafting investor communications instructs EVA to write in formal English, avoid speculation, and always quantify claims with numbers. A separate creative brainstorming conversation tells EVA to think laterally, ignore constraints, and prioritise originality over accuracy. Both run simultaneously — each with its own character.*

---

## Managing a conversation

The **⋯ menu** in the top bar (and on each row in the sidebar) has the actions for one conversation: **Rename**, **Instructions for this chat**, **Move to project…**, **Export** (as JSON, Markdown or text) and **Delete**. When you delete a conversation, EVA asks what to do with files in your [file library](02-context-and-attachments.md#the-file-library) that only that conversation used; you can tick the ones to remove, and tell EVA to always do the same.

Each message you sent has its own **⋯ menu** with three more actions — rewind, fork and summarize — covered in [Rewind, fork and summarize](08-rewind-fork-and-summarize.md).

---

## Watching EVA work

While EVA works, the conversation shows its words and **folds the work behind one quiet line**, instead of streaming every step in the open. A run of consecutive tool calls, reasoning and helpers is one closed line:

- **While it runs**, the line is live: a spinner, what EVA is doing right now (*"Reading notes.txt"*, *"Searching the web for…"*, or its own short description of a command), and how long the group has been going. Between calls it shows what the group has done so far (*"Wrote 3 files"*). If EVA is waiting for you, it says **Waiting for your answer**, with no spinner and no clock.
- **When it finishes**, the line summarises what happened, in order: *"Ran 3 commands, read 2 files"*, *"Edited replay.py, ran a command"*, *"Delegated to md-file-counter"*. A failure shows **· N failed** in red.
- **Click the line** to open it and see every tool call, its arguments and its result, and any helper's thread. A group you've opened stays open while it grows.

Text, a plan, a question, an error or a coordinated multi-agent run end a group, so you always see EVA's reply and its decisions in the open. For the full checklist and helpers, open the **Run** tab — see [Activity, Alerts and the Preview Pane](07-activity-and-preview.md#the-run-tab).

---

## Questions and suggestions from EVA

EVA can speak up in the middle of a run, in a card in the conversation:

- **A question.** When EVA needs something only you know, it asks with a card of choices. You can answer, type your own answer, or skip. See [Approvals](04-approvals.md#when-eva-asks-you-a-question).
- **A suggested task.** While working on one thing, EVA may notice a separate job and offer it as a **Suggested task** card, without stopping what it is doing. **Start task** begins a new chat that runs straight away, in the same project as this one; this chat stays where it is, and the new one appears in the sidebar. **Dismiss** closes the card. EVA offers at most three per run, and a card nobody acts on expires after 14 days.

---

## Chats that start other chats

A chat started from a suggested task is a **child** of the chat that offered it. Parent and child can talk to each other:

- **A child reports back.** When a child finishes a run that the card started, its final answer is sent to the parent as a **Report from the child chat**. The report wakes the parent, which starts a turn of its own to read it. A background helper that a chat started also reports when it ends.
- **Either side can message the other.** A parent can send a message to a child, and a child to its parent. A message to a chat that isn't busy wakes it and starts a turn with the message as its first message; a busy chat reads it before its next step. Messages are shown as quoted cards ("Message from the parent chat", "Report from the child chat"); a name in the card opens that chat.
- **Limits.** A pair of chats can exchange 20 messages an hour, and a chat is woken by messages at most three times in a row without you writing in it. After that, further messages wait for the chat's next turn and an alert tells you that a chat has a message waiting.
- **A message is an instruction from the parent, not from you.** Anything the child does about it still goes through your approvals.

### Removing finished chats

A child chat is started for one job. Once the parent has taken in its results, EVA can ask to remove it. A dialog shows the chats it would remove, what each child set up (daemons or agents it created, for example) and any running processes, and lets you choose. Removing a chat **cleans up; it doesn't undo**: files, memory and project notes the job produced stay. Removed chats go to the trash (7 days) unless they're too large for it. You can also tick **Also remove the chat it started** when you delete a parent yourself.

---

## Files a conversation creates

When EVA works in a chat, files it creates or downloads go to that chat's own working folder (or to the project's folder, in a project). Throwaway material — raw downloads, experiments — goes in a **scratch** folder that EVA clears itself, and that expires a week after the chat's last message. A chat that is moved into a project takes its files along. See [Storage and cleanup](../14-analytics/02-storage-and-cleanup.md).

---

> **Next:** [Context & Attachments](02-context-and-attachments.md) — sharing documents, images, and past work with EVA.
