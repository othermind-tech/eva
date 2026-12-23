# Approvals

EVA can take actions beyond generating text — reading and writing files, running shell commands, calling external services, deleting records. Some of these are consequential or hard to undo. This page explains when EVA stops to ask you, what you can answer, and the settings that control it.

When EVA needs a decision from you, it shows a card in the conversation labelled **Needs your input**. A run that is waiting for you is paused: nothing happens until you answer, and if nobody answers within the time limit, the run is cancelled and EVA says that the time ran out.

---

## Two kinds of safeguard

1. **Approval settings you choose** — how often EVA asks before using tools, and the highest kind of action it may take.
2. **Safeguards that always apply** — EVA asks in certain situations whatever your settings say: a risky action, a protected file, a change outside your workspace, a change to a project's rules.

Read-only actions (searching the web, reading an ordinary file, listing a folder) never ask for approval.

---

## Approval mode

Choose it under **Settings → Permissions and safety → Tool approval**, or with the modes button next to the message box. It applies to **new chats** (it is the default for conversations you start after changing it).

| Mode | What happens |
|------|--------------|
| **Auto** *(default)* | EVA does not ask before ordinary tool calls. The safeguards below still apply, so it asks about risky actions, protected files and changes outside your workspace |
| **Ask** | EVA asks before every tool call that changes something (a write, a delete, a shell command, an external call). Reading never asks |
| **Trust** | EVA asks the first time it wants to change something in a conversation. Once you approve, it runs further ordinary calls in that conversation without asking, for up to seven days. Safeguards that always apply still ask |

**Auto** keeps out of the way for routine work. Because it only stops for things the safeguards consider risky, choose **Ask** when you are working on unfamiliar code or sensitive data and want to see each change before it happens.

### What an approval card shows

The card shows the exact action — the command, the file path, the arguments — not a summary. A short line above it gives the model's own reason for the call (*"to check the test results"*). That reason is the model's claim, not something EVA has verified: what you approve is the action itself.

Your answers:

- **Allow once** — EVA takes this one action and carries on. The next change asks again (or, in Trust mode, stops asking for the conversation).
- **Deny** — EVA doesn't take the action. For an ordinary tool call, EVA is told and carries on without it. For some questions below, denying stops the run; the card says which.

A long argument — a whole file's contents, a script — is shown in full in a scrollable box. It is open by default, because it is the thing you are approving.

---

## Allowed authority

**Settings → Permissions and safety → Allowed authority** sets the most powerful kind of tool EVA may use:

| Level | Tools EVA may use |
|-------|------------------|
| **Read** | Read-only tools only: nothing is changed |
| **Mutating** | Read-only tools and tools that change something |
| **All** | Also tools that delete or overwrite |

A tool above the ceiling is refused, whatever the approval mode. This is a hard limit, not a question: use it when you want a guarantee that nothing is written in a session.

---

## Safeguards that always ask

These ask whatever your approval mode is — including Auto and Trust.

### Changes outside your workspace

Writing, editing or deleting a file outside your workspace — the conversation's folder, your project's folder, or your EVA workspace — asks first. EVA can manage files anywhere on your machine, but "anywhere" is exactly what you want a say in if a task were steered wrong, for example by something malicious in a web page or document it read. Reading files is not affected.

### Risk guard

Every action that changes or deletes something is rated **low**, **medium** or **high** by fixed rules that look at the tool and at what the action does: a shell command is read piece by piece (pipes, redirects, commands wrapped in `bash -c`, PowerShell, `cmd /c`, inline interpreter code), pushes and web posts count, and an action that follows reading outside text (a web page, an MCP server's reply) is rated higher. A command EVA cannot read is rated high.

**Settings → Permissions and safety → Ask before risky actions** chooses what asks:

| Setting | Asks about |
|---------|-----------|
| **High risk only** *(default)* | Actions rated high |
| **Medium and high** | Actions rated medium or high |
| **Never** | Nothing — the rules still rate actions, but never interrupt |

The card says **Risky action**, shows the reasons first, then the command. **Allow once means this one call only**: the card offers no "for the rest of the conversation", and EVA asks again next time. Deny stops the run.

**In a daemon run, a risky action is refused**, because nobody is there to ask.

The risk guard is a safety net, not a guarantee. It does not read script files EVA wrote earlier and then runs, doesn't know that a downloaded file is untrusted, and if it fails internally it lets the action through (and logs a warning).

**Second opinion (optional, off by default).** Under **Advanced: second opinion on risk** you can have a model, or a decision service you run, rate calls too. It can only make an action count as riskier; if it fails or is slow, EVA ignores it. EVA sends it the action's arguments with secrets masked, and your request text only if you turn that on. See [Privacy & Security](../16-appendix/02-privacy-and-security.md#network-activity-what-eva-contacts-on-its-own).

### Protected files

Some files should rarely be touched by an agent. EVA keeps a **built-in list** — environment files such as `.env` (but not `.env.example`), private keys and certificates, `.ssh`, cloud credential files, `.npmrc`, `.netrc`, `credentials.json`, and EVA's own settings and database — and you can add **your own patterns** under **Settings → Permissions and safety → Protected files** (one pattern per line, in the style of a `.gitignore`).

- Before a file tool reads or changes a protected file, EVA asks (**Protected File**: it shows the path and which pattern matched). Allowing covers that one path for the rest of the conversation. A different protected file asks again. **Denying stops the run.**
- Search results leave protected files out, and say that some were left out.
- **A daemon is refused** — it can't ask.
- This guards EVA's *file* tools. A shell command can still reach a file by a route no pattern sees. It is a guard, not a sandbox.

### Changes to project rules

Each project has a `policies` file of rules that are added to every prompt in the project. Because a change there affects everything the project does afterwards, EVA asks before changing it (**Project Rules Change** — it shows the rule being added, replaced or edited).

**Settings → Permissions and safety → Changes to project rules**:

| Setting | Behaviour |
|---------|-----------|
| **Ask every time** *(default)* | Every change waits for you |
| **Ask once per conversation** | One approval covers the rest of that conversation |
| **Apply automatically** | Changes are applied without asking |

When the project's memory or a daemon wants to change the rules and nobody can be asked, the change is saved as a **proposal**. The project page shows pending proposals with **Approve** and **Reject**; one that nobody acts on within seven days expires and is never applied.

### Starting a helper again after you stopped one

If you stop a helper (a subagent) mid-run, EVA will not simply start another one: its next attempt asks first (**Start a helper again?**). **Don't allow** does *not* stop the run — it goes on without the helper. See [Subagents](../08-subagents/01-what-are-subagents.md).

---

## Plan approval

Tool approvals gate individual actions once a task is under way. **Plan approval** is a separate, optional gate before anything runs.

Turn it on with **Settings → Behaviour → Plan approval** (off by default). In [Plan mode](../04-plan-execute-verify/01-what-is-pev.md), EVA then pauses after drafting its step-by-step plan and shows an **Execution plan** card. Click any text in it to change it.

| Button | What happens |
|--------|--------------|
| **Approve plan** | EVA runs the plan exactly as written |
| **Save edits & approve** | Appears once you've changed something (the goal, a step's title or description, or you removed or added a step). EVA runs your edited version. If an edit leaves a step incomplete — an empty title, say — EVA says so on the card and keeps your other edits |
| **Ask for changes** | Type what EVA should change. EVA writes a revised plan and asks you again. This can repeat for up to two rounds |
| **Reject** | Cancels the run before any step runs |

---

## When EVA reaches its step limit

A long task can hit the **step limit** — the number of steps EVA may take in one part of a task. EVA pauses and asks, in an alert: *"EVA has used all N steps for this part of the task. Allow more?"* There are three answers:

| Answer | What happens |
|--------|--------------|
| **Stop here** | EVA ends the task cleanly with whatever it has finished, and writes its best answer |
| **Allow more** | Another round of the same size, then it asks again. How many times you can do this is **Settings → Behaviour → Step extensions** |
| **Keep going for this task** | EVA passes the limit without asking again for the rest of this task. It does not use up your extensions, and it never carries over to your next message |

**Always keep going.** If you'd rather not be asked, set **Settings → Behaviour → When a task reaches its step limit** to **Keep going** (the other choice, **Ask me**, is the default). Keep going can take longer and use more of your model credit, so EVA still has a **safety ceiling**: after **300 tool calls** in one task it asks again — *"Safety limit reached (N tool calls) … Allow more?"* — and **Keep going for this task** then buys another full ceiling.

**Step extensions set to 0** doesn't remove the limit: EVA simply stops at it and gives its best answer. Keep going passes the limit even then. A **daemon** is never kept going — it always stops at its own **Max steps**, because nobody is there to answer.

If you don't answer, EVA stops after an hour rather than waiting for ever. When you allow more, EVA carries on with exactly the call that was interrupted.

---

## When EVA asks you a question

Sometimes EVA needs information that only you have — which database to use, which of two designs you prefer. It can ask in the middle of a run, with a card of one to four questions. Each has a short list of choices; you can pick one or several, type your own answer under **Other**, or **Skip** a question. **Skip all** skips the whole set, and **Submit** (or Ctrl+Enter) sends your answers.

- Skipping or letting the time run out does **not** end the run. EVA is told you skipped, or that nobody answered, and decides for itself or says what it needs. It won't ask the same question again straight away.
- A question waits up to an hour.
- Only a chat or a plan run can ask you a question. A daemon, which has nobody to ask, cannot.

---

## Approvals in a daemon

A daemon runs without a chat window, so it can't show you a card. If an approval is needed — your mode is **Ask**, for instance — the daemon **waits up to an hour** and EVA raises an alert (**"&lt;daemon&gt; is waiting for your approval"**) with a **Review** button that opens the card. If you deny, or nobody answers in time, the run ends as **Cancelled** — it is not counted as a failure, and nothing is retried. Risky actions and protected files in a daemon run are refused outright. See [Daemons](../09-daemons/01-what-are-daemons.md).

---

## Shell safety

Shell access is one of EVA's most powerful capabilities. Shell safety is a layered command check that runs before every shell command — in addition to the approvals above.

**Absolute blocks — refused regardless of any setting**

- **Fork bombs** — patterns that spawn uncontrolled processes
- **Interactive terminal commands** — editors (vim, nano), shells with no arguments, interactive database clients, pagers. They need a live terminal and would hang
- **Catastrophic destructive operations** — `rm -rf /`, filesystem formatting (`mkfs`, `fdisk --script`), raw disk writes (`dd of=/dev/sda`), disk shredding tools

**Conditional blocks — blocked by default**

- **Outbound network commands** — `curl`, `wget`, `nc`, `ssh`, `scp` and similar
- **Commands targeting paths outside your workspace** — a command that names an absolute path outside the active workspace is blocked until you approve it
- **`sed -i` on external paths**

On Windows, the check understands drive-letter paths and network shares, treats `C:\Windows`, `Program Files` and `ProgramData` as ordinary places to run a program from, and recognises switches such as `cmd /c` or `dir /s` as switches rather than paths. A path it can't resolve — an unreachable share, say — counts as outside the workspace.

**Shell safety switch.** **Settings → Permissions and safety → Shell safety** restricts the shell to inspection only: every command is classified first, and anything that isn't purely read-only is blocked. Allowed: file inspection (`cat`, `head`, `diff`), listing (`ls`, `find`, `tree`), search (`grep`, `rg`), system information (`ps`, `df`, `du`), and read-only git (`git status`, `git log`, `git diff`). Blocked: everything that writes, modifies, installs or deletes. Use it for a hard guarantee that a session can look but not touch.

**Background processes.** If a command starts a background process with `&`, EVA shows a warning: such a process is detached from EVA's tracking. For long-running work, use the background-process tool (see the Activity tab) or a daemon.

---

## What approvals don't do

- **No sandbox.** EVA runs commands as you. Approvals, the risk guard and protected files reduce the chance of a bad action; they do not contain one.
- **A model's stated reason isn't checked.** The line explaining a call is the model's words.
- **Rewind can undo many file changes.** If an action goes wrong, see [Rewind, fork and summarize](08-rewind-fork-and-summarize.md) for rewinding a conversation and putting the changes back.

---

> **Next:** [Conversation History](05-conversation-history.md) — finding, organising, and exporting past conversations.
