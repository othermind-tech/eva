# Storage and Cleanup

EVA keeps a lot on your computer: your conversation record, the files it creates while working, restore points for rewind, the database and logs. **Storage and cleanup** shows where the space goes, warns you before the disk fills up, and helps you clear what you no longer need — without ever touching anything until you confirm.

Open it from the account menu → **Storage and cleanup**. It has three tabs: **Overview**, **Clean up** and **Trash**. Each loads only when you open it, because measuring means reading the disk.

---

## Overview

The Overview shows **how much space EVA uses** and what takes it up:

- A **bar** splits the total into sectors, and a list names each sector with its number of files and size. Colour never carries the meaning on its own. If a measurement ran out of its time budget, the figure reads **At least N**.
- A project that lives in a folder of your own (an existing codebase, say) is **not** EVA's storage: it is listed apart and left out of the total.
- Below it are the **database and logs** (shared, not part of the total).
- A **disk line** shows how much space is free on the drive.

### Sectors

| Sector | What it is |
|--------|-----------|
| **Working files** | What EVA created or downloaded while working in your chats, results included. Kept until the chat goes |
| **Scratch space** | Throwaway material runs make and clear themselves — downloads, raw data, experiments |
| **Conversations** | The records of your chats |
| **Restore points** | The saved copies that let a rewind put files back |
| **Uploads** | Files in your [file library](../02-conversations/02-context-and-attachments.md#the-file-library) — with an **Open file library** button |
| **Project files, Project notes, Knowledge** | In a project: its files, EVA's notes (`.eva`) and its documents |

You can see storage **per project** too: a collapsed **Storage** section on the project's Overview shows the same sectors for that project, measured only when you open it.

### Low disk space

EVA keeps a floor of free space — **2 GB** by default. Below it, EVA **does not start** uploads, file-writing tools or shell commands, and says how much is free; reading, listing and deleting still work. A **red alert** with **Open storage** appears on the main screen once after you sign in (and whenever a storage measurement finds you below the floor). Free some space, and the alert clears.

### Clearing working files and restore points

On the Overview you can **Clear files not touched for N days**, or clear one chat's files (the biggest chats are listed under their sector). A dialog shows exactly what would be removed and notes anything that matters — for example that clearing restore points means those turns can no longer be rewound for their files — and nothing is removed until you confirm. Chats that are running a response are skipped.

---

## Clean up

**Clean up** finds things you probably don't need, lists them, and lets you choose. Press **Scan** — it changes nothing. The result is grouped:

| Group | What may be listed |
|-------|--------------------|
| **Leftovers** | Things nothing in EVA refers to any more: the files and restore points of a chat that no longer exists, run records of a deleted daemon, library files no entry lists, search-index entries of a removed document, temporary files EVA left behind |
| **Chats** | Empty chats and failed chats (7 days old or more), and chats nobody has touched for 180 days. Never ticked for you |
| **Working files** | Scratch files of old chats (nothing changed for 30 days) |
| **Restore points** | The before-images of old chats |
| **Database** | Free space inside the database file, given back by compacting it |

Each row shows what it is, in plain words, what will happen to it, its size and age, and a **safety badge** — **Safe**, **Check first** or **Review** — with an icon as well as colour. An **action marker** says what the cleaner will do: *To the trash*, *Deleted immediately*, *Trash and delete*, or *Compacts*. Only rows that are safe to clear are ticked to start with. Open a row to tick individual items; items are shown by title, never by file path.

**Clean selected…** opens a confirmation that repeats the two groups — *moved to the trash* (recoverable for 7 days) and *deleted immediately* (cannot be undone) — and then runs. Afterwards you see what was moved, what was deleted, how much space the database gave back, and anything **skipped or failed**, with the reason.

Rules that keep it safe:

- Only things EVA made itself are considered. A folder with any other name is never listed.
- Anything changed in the last hour is skipped, and a chat with a run in progress is never offered.
- A chat that EVA's memory refers to is never offered, because its record is where a remembered fact came from.
- A project's own files are never cleaned — only the places EVA owns (its `.eva/scratch` folder, for instance).

---

## Trash

Things the cleaner moves aside go to the **Trash** first. Each item shows its title, size and **N days left**:

- **Restore** puts it back. Restoring a chat does not bring back its file-library links, saved plans, wake-ups or run detail.
- **Delete now** removes one item for good; **Empty trash** removes everything.
- A line shows the trash's capacity and when it was last cleared automatically.
- Items stay for **7 days**, then are removed. The trash holds at most 1 GB; anything that wouldn't fit — or that is over 100 MB — is deleted instead of moved, and the confirmation says so.

Some items say why they are there: *Cleared by the model* (EVA cleared its own scratch space), *Removed because the chat was idle* (a chat's scratch space, a week after its last message), or *Removed by its parent chat*.

---

## What EVA cleans up by itself

A daily background task does a few things without asking:

- **Idle chat files.** Working files of a chat that has had no new message or file change for **90 days** go to the trash (kept 7 days). A chat that belongs to a project never expires, and nothing is removed if EVA can't read its own database.
- **Scratch space.** A chat's scratch folder goes to the trash a week after its last message; a daemon run's scratch is deleted when the run ends well, or kept three days if it failed or was stopped.
- **Old run detail.** Per-run detail older than 90 days is folded into your usage totals — see [Usage & Costs](01-usage-and-costs.md#how-long-usage-history-is-kept).
- **Logs.** EVA's log files are size-limited and removed after 30 days.
- **Expired items.** Suggested tasks nobody acted on (14 days), delivered messages between chats (30 days) and expired memory notes (an old error entry, after 90 days).

---

## Scratch space

Each chat, helper and daemon run has its own **scratch space**: a folder inside the working folder it uses — `.eva/scratch/` in a project, or the chat's own folder — for material it won't keep. EVA's own `.gitignore` keeps it out of version control. EVA is told the relative path, clears it with its `scratch_clear` tool when it's done, and may read the scratch space of chats it started, but never a parent's or a sibling's. Deleting a chat or a daemon deletes its scratch, and moving a chat into a project takes it along.

---

> **Next:** [Configuration Reference](../15-configuration/01-configuration-reference.md) — every `eva.env` setting and what it controls.
