# Memory & Privacy

EVA's memory is yours. It lives on your machine, it's readable in plain text, and you have complete control over what stays and what goes.

---

## Where memory is stored

Your memory is stored in EVA's local database (`eva.db`, in `%USERPROFILE%\.eva`), together with your settings, agents and project details. A readable summary of your personal facts is also kept in your workspace folder (see below). Nothing is uploaded to a server. Nothing is synced to a cloud account.

The database is a single file on your machine. Memory facts, agent entries, session configuration — all of it is local, and there is no remote copy. Note that your **conversations** are not in that file: they are kept as a separate record in `%USERPROFILE%\.eva\transcripts`. A copy of only `eva.db` is therefore a backup of your memory and settings, not of your conversations; see the backup section below.

---

## What your LLM provider can see

When you send a message, EVA constructs a prompt that includes your conversation messages and, usually, a compact memory block derived from your stored facts. That prompt goes to your configured LLM provider.

The provider sees:
- Your current conversation messages
- The injected memory block (a compact plain-text summary of your stored facts)
- Project context, if you're in a project conversation

The provider does **not** have access to your database. It receives only what's included in the prompt at the time of the call — nothing more. Your stored facts reach the model as formatted text in the system prompt, the same way any other context does.

This means EVA's memory system has no special exposure compared to anything else in your prompt. If you're comfortable with your conversations going to a given provider, memory injection doesn't change that calculus.

---

## Inspecting your memory directly

The rendered version of your memory profile lives at:

```
~/eva_workspace/{user_id}/memory/facts.md
```

This is a plain Markdown file, readable in any text editor. It's the exact text injected into your system prompt — no transformation, no hidden formatting. What you see in the file is what EVA sees when it constructs a prompt.

The file is rebuilt automatically within a few seconds after any memory write. If you've just added or deleted a fact through the UI and want to verify the change, reading this file confirms exactly what EVA will use.

---

## Backing up your memory

To back up everything EVA knows about you, close EVA and copy two folders: your EVA application data folder (`%USERPROFILE%\.eva`, which holds the database and your conversation record) and your workspace folder (`~/eva_workspace/`, or the one you chose). Your saved API keys are not in either folder.

For the full backup, restore and deletion steps — including how to remove API keys from the credential store — see [Privacy & Security](../16-appendix/02-privacy-and-security.md#backing-up-your-data).

---

## Deleting your memory

**Individual facts** — open **Capabilities → Memory → User Facts** (account menu → Capabilities), find the entry, and click the delete button. Your memory profile updates automatically. You can also ask EVA to forget something in a conversation.

**All user facts at once** — **Clear all user facts** on the User Facts tab deletes every fact about you after a confirmation that says it cannot be undone. Agent memory is not affected.

**Agent memory** — the **Agent Memory** tab shows what EVA has noted while working. Choose a scope (normally the project's name) and press **Clear scope** to delete every entry in it — again after a confirmation that cannot be undone. To remove a single entry, ask EVA in a conversation to forget it.

**Rewinding a conversation** — if EVA learned facts during a turn you rewind, you choose whether those facts are deleted or kept. You can set the default under Settings → Memory → Rewind.

**Everything** — for a complete reset, follow the full-wipe steps in [Privacy & Security](../16-appendix/02-privacy-and-security.md#deleting-your-data). Deleting only `eva.db` removes your memory, settings and project details, but not your conversation record or workspace files.

---

## Going completely airgapped

If you configure EVA to use a local Ollama model, your conversations and memory never go to an external AI service. Your conversations go to a local process. Your memory is stored locally. (Tools that reach the internet — such as web search, if EVA uses it — still contact those services; see [Privacy & Security](../16-appendix/02-privacy-and-security.md#network-activity-what-eva-contacts-on-its-own).)

This is the configuration for users who require complete data locality — air-gapped workstations, regulated environments, or simply a preference that no information touches an external service. EVA's full feature set, including memory, projects, daemons, and PEV mode, works identically with a local model.

---

> **Next:** [Knowledge Base](../07-rag/01-knowledge-base.md) — how EVA searches documents and indexes knowledge for retrieval.
