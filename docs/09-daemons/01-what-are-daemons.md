# What are Daemons?

A daemon is a background AI agent that runs on its own schedule — no conversation required, no message from you needed. You configure it once: give it a system prompt, tell it what to do each time it wakes, decide when it should run. From that point, it operates independently, using tools, making decisions, and producing results whether you're at your desk or not.


---

## Daemons vs subagents

Subagents are called by an orchestrating agent to handle a specific subtask within a running PEV execution — they exist for the duration of that task, then disappear. Daemons are entirely independent. They are not summoned by an orchestrator; they wake on their own, run a full reasoning loop, and go back to sleep. They persist across sessions and accumulate a history of their runs.

---

## How daemons get triggered

A daemon can wake up in four ways.

**Scheduled** — there are two kinds of schedule, and a daemon has one or the other.

- **Every …** — a run **interval** (minimum 60 seconds). Presets in the app are 1h, 6h, 12h, 24h and 7d.
- **At set times** — a **clock time**, such as *weekdays at 09:00*. Choose a preset — **Hourly**, **Daily**, **Weekdays**, **Weekly** or **Monthly** — or **Custom**, a small form: a time of day (or every 1, 2, 3, 4, 6, 8 or 12 hours at a minute), the days (every day, days of the week, or days of the month including *Last day*) and the months. **Edit as a cron line** shows the underlying five-field line. A **time zone** box defaults to this computer's zone. As you type, a preview explains the schedule in words and lists the **next three run times** in that zone; if the schedule isn't valid, the preview says why and Save is blocked. From the screen, clock-time runs must be at least an hour apart.

The scheduler runs as part of EVA's backend — so the EVA app must be running for scheduled daemons to fire. To have EVA running whenever you're signed in to Windows, turn on **Settings → About → Start EVA when I sign in**: EVA then starts in the tray, with no window, so your scheduled daemons can run. Daemons run only while EVA is running, so if EVA is not running after you sign in, open it yourself. It doesn't wake or start the computer; a time missed while the computer was off runs once when EVA starts, if it is at most 7 days old. Each daemon also gets a fixed small delay (up to two minutes) after its time, so many daemons set for the same minute don't all start at once.

**If EVA wasn't running at the time.** A clock-scheduled daemon found more than five minutes late runs **once**, for the most recent time it missed, provided that time is no more than 7 days old; older misses are dropped. The daemon page says *"The last run started N after its time: EVA was not running then."* If a run is still going when the next time arrives, that time is skipped and noted on the page. An interval daemon never "catches up".

**Manual** — you click **Trigger now** on the daemon's card or page (**Capabilities → Daemons**). Useful for daemons where timing is irregular or you want to fire a one-off run on demand. On the daemon's **Monitor** you can type **Add context for this trigger**: the text is added to the daemon's task for that one run and isn't saved. (A script daemon has no model to give context to, so the box is disabled for it.)

**Webhook** — each daemon can be assigned a secret webhook URL from within its settings. Any external system that can make an HTTP POST request can trigger that daemon: a CI pipeline, a GitHub Action, a monitoring alert, a cron job on another server. An optional JSON payload in the POST body is forwarded to the daemon as part of its activation context. The URL acts as the credential — keep it secret; if compromised, revoke it and generate a new one.

**Event-based** — a daemon can subscribe to internal EVA events and fire automatically when they occur. Currently supported events: `execution.completed` (fires when any EVA execution finishes) and `execution.failed` (fires when any execution fails). Use this to build automatic responses to things happening in EVA. A daemon linked to a project only reacts to events from that project; a daemon with no project reacts to events from anywhere. A daemon reacts only to events from **your own** executions, never another account's.

A daemon can combine trigger modes — for example, a scheduled daily run plus a webhook for on-demand firing.

---

## What a daemon does when it runs

Each time a daemon wakes, it runs as a full AI agent: its configured system prompt sets its persona and purpose, its trigger message is sent as the opening instruction, and it executes its reasoning loop using whichever tools it has access to. It can read and write files, search the web, call external APIs, query the Knowledge Base, store things in memory, and update project artifact files.

A daemon can't interact with a live conversation while it's running, and it can't ask you a question mid-run (the *ask you a question* tool is only for chats). It *can* need your approval — see [Approvals while a daemon runs](#approvals-while-a-daemon-runs) below. The step limit works differently from a chat, too: a conversation can ask you whether to continue when it runs out of steps, but nobody is there to answer a daemon, so a daemon that reaches its **Max steps** stops cleanly right there — with a best-effort answer if it has one, and an error if it doesn't. If a job routinely needs more room, raise the daemon's own Max steps.

While a daemon is running it shows in the [Activity tab](../02-conversations/07-activity-and-preview.md), and you can cancel it — cancelling genuinely interrupts the run.

---

## One run at a time

A daemon never runs two copies of itself. What happens to a start while a run is going depends on what started it:

| Started by | While the daemon is running |
|-----------|------------------------------|
| The schedule | Skipped (noted on the page) |
| **Trigger now** | Refused, with a prompt asking whether to **queue** one |
| **Sync now** (project sync) | "Already running" — nothing waits |
| A webhook, an event, or EVA's own `trigger_daemon` tool | Waits in line, up to 10 together; more than that are refused (an event is dropped and logged) |

A waiting run uses the daemon's settings as they are when it starts. The line is dropped if you stop, pause, disable or delete the daemon, and it doesn't survive an EVA restart.

---

## Approvals while a daemon runs

A daemon has no chat window, so nothing can show it an approval card. When a daemon needs your answer — your tool approval mode is **Ask**, say — it **waits up to an hour**, and EVA tells you:

- an **alert**, *"<daemon> is waiting for your approval"*, with a **Review** button that opens the approval card,
- a line on the daemon's card and a **Waiting for approval** badge on its Monitor, and
- a Windows notification when EVA isn't the window in front.

If you deny, or nobody answers in time, the run ends **Cancelled** (and says so — *"approval timed out"* is not shown as *"cancelled by user"*). Actions that would need an answer *and* are risky or touch a [protected file](../02-conversations/04-approvals.md#protected-files) are **refused** in a daemon run instead of asked about. See [Approvals](../02-conversations/04-approvals.md).

---

## Script daemons

Some jobs don't need a model: report the free disk space every morning, call a home-automation hub at a set time, copy a file. A **script daemon** runs a **saved script** each time it wakes — no model call, no provider, no key, no tokens.

- **Choosing it.** In the daemon's **What it does** section, choose **Run a saved script** and pick a script from the list (it shows size, description, which daemons run it and any warning). The behaviour, model and tool sections are hidden, because they don't apply; schedule, retries, events, webhook, project and history all work as usual. A card shows a **Script: name** badge.
- **Where scripts come from.** The easiest way is to ask EVA in a chat — *"set up a daily disk-space daemon that doesn't use a model"* — and it saves a script and creates the daemon. Saving a script needs your approval, and the approval card shows **the whole script**, because it will then run on its own with no model checking it: read all of it before approving. **Capabilities → Scripts** lists your saved scripts, shows a script's text, and deletes one (a script a daemon uses can't be deleted until the daemon stops using it). Uploading a script from the screen isn't available yet.
- **How it runs.** Python (`.py`), PowerShell (`.ps1`), batch (`.bat`, `.cmd`) or bash (`.sh`), chosen from the file's extension, as a separate process with your permissions — like a hook script or a shell command. It runs with EVA's provider keys stripped from its environment, and receives the run's facts (the daemon, run id, trigger text, workspace, project) as JSON on its input and as `EVA_*` variables. `EVA_SCRATCH` points to a folder for throwaway files, which is deleted when the run ends well.
- **Limits.** 5 minutes per run, output kept up to 64 KB, and a script file up to 256 KB. A script can't reach EVA's database or API.
- **Outcome.** Exit code 0 is success. Exit code **75** means *failed for now, try again* and, like a timeout, is retried under the retry policy. Any other exit code, a script that can't start, or a missing interpreter is a permanent failure.
- **Python on Windows.** EVA tries each candidate interpreter and uses the first that really runs (the Microsoft Store's placeholder `python3` is skipped). Set `EVA_SCRIPT_PYTHON` to name one explicitly.

---

## Deleting a daemon

Deleting a daemon removes its settings **and the record of its runs** (the cost of those runs stays in your usage totals). The delete button opens a dialog that says so plainly and offers **Pause instead** — Pause keeps the history, and a run in progress finishes. For an already-paused daemon, the dialog only offers Delete.

---

## Daemon lifecycle

| Status | What it means |
|--------|--------------|
| **Idle** | Waiting for the next scheduled run or trigger |
| **Running** | Currently executing — a new trigger during this window is skipped, refused or queued (see [One run at a time](#one-run-at-a-time)) |
| **Paused** | Auto-scheduling suspended; you must resume it manually |
| **Permanently failed** | Exceeded the maximum retry attempts; requires a manual failure reset before it can run again |

If a daemon's linked project is paused or archived, the daemon is automatically disabled and cannot be triggered until the project is resumed.

---

## Retry policy

When a daemon run fails, EVA can automatically retry it. The retry delay starts at the configured base value and doubles with each attempt (exponential backoff). If the run still fails after the maximum number of retries, the daemon moves to permanently failed status and stops until you reset it.

You configure three things:

- **Retry on failure** — whether to retry at all (on by default)
- **Max retries** — how many consecutive failures before permanent failure (0–10, default 3)
- **Retry delay** — base delay before the first retry, in seconds (minimum 60s; doubles each attempt)

---

## Configuration

| Setting | What it controls |
|---------|-----------------|
| **Name** | Unique slug for this daemon. Cannot be changed after creation. |
| **Kind** | **Standard** (the default) or **Supervisor**. A supervisor is a daemon whose job is to manage long-running background processes — start a dev server, read its output, stop it when it's no longer needed — using the `background_process` tool. Both kinds run exactly the same way; the label just makes the purpose clear in your list of daemons. A third kind, *system*, is reserved for daemons EVA creates itself (see below) and can't be chosen. |
| **Description** | What this daemon is for. |
| **What it does** | **Ask a model** (the default: a full agent run) or **Run a saved script** — see [Script daemons](#script-daemons). |
| **System prompt** | The daemon's persona, purpose, and operating rules. An **Enhance** button next to the field expands a rough draft into a fuller prompt using AI — available whenever a provider is configured. |
| **Trigger message** | The instruction sent to the daemon each time it wakes. Think of it as the "what to do now" message. |
| **Provider / Model** | Which AI provider and model to use. Leave blank to inherit from your session. |
| **Max steps** | Maximum reasoning iterations per run (1–20). |
| **Tools** | Which tools this daemon can use. Leave empty to inherit all your enabled tools. |
| **Schedule** | **Every …** (an interval in seconds), **At set times** (a clock schedule with a time zone), or **Manual only** (no automatic scheduling). |
| **Event subscriptions** | Internal EVA events that trigger this daemon automatically. |
| **Project** | Optional project scope. If set, the daemon is linked to that project's context and appears only in the project's **Daemons** section — not in the global Daemon Agents list. |
| **Enabled** | Whether automatic scheduling and triggering are active. |
| **Retry policy** | Retry on failure, max retries, retry delay. |

---

## Execution history

Every daemon run is recorded. The **history** on a daemon shows its last 50 runs — status, duration, which model and provider handled the run, token usage, and any error messages. EVA keeps the detail of the **last 50 runs** of a daemon; older ones are folded into your usage totals.

The **Monitor** button opens one run step by step. A picker chooses **Latest**, **Last completed**, **Last failed** or **Last cancelled**, so *"why did it fail at 09:00?"* is answered by **Last failed** even if later runs succeeded. The summary shows the status (*Completed*, *Failed*, *Cancelled* or *Running*), why it ended, the time and duration, and the model and tokens. Below it, the steps: what started the run (*Started by*), what the model said, the tools it called (open one for the full arguments and result), a script run's output, and any approval asked. If the run used helpers, a **Subagents** card lets you open each one's thread. A run still in progress refreshes every few seconds.

A run you stop, or one whose approval you refuse or nobody answers, ends as **Cancelled**: it is not counted as a failure, the failure count doesn't change, and nothing is retried.

---

## Integration with PEV tasks

Daemons are not isolated from EVA's planning system. An orchestrating agent running a PEV task can directly trigger a daemon, either to kick off background work or to use a daemon's output as part of the task itself. This is how standing infrastructure and on-demand task work connect.

There are two modes.

**Signal (fire and forget)** — the orchestrator triggers a daemon and immediately continues with its own work, without waiting for the daemon to finish. The daemon runs independently in the background. Use this when you want a side effect — notify someone, log a result, kick off a monitoring sweep — without blocking the main task.

**Await (blocking call)** — the orchestrator triggers a daemon and waits for it to finish, receiving its output as a result. The orchestrator uses that output to continue the task. Wait time is bounded by a configurable timeout (default 60 seconds, maximum 5 minutes). If the daemon doesn't finish within the timeout, the orchestrator gets an error and the daemon continues running in the background. Use this when you need the daemon's output as an input to the current task.

**Pause and resume** — for a daemon that takes longer than the wait limit, the orchestrator can trigger it as a signal and then *pause the whole task* until the daemon finishes (or a timer runs out, whichever comes first), resuming on its own afterwards. No connection is held open in the meantime. The paused task shows in the [Activity tab](../02-conversations/07-activity-and-preview.md), where you can resume or cancel it. Cancelling the pause does not stop the daemon it was waiting on.

**Example:** You have a `slack-notifier` daemon configured to send a formatted message to a Slack channel via webhook, and a `data-fetcher` daemon that calls an internal API and returns a JSON report.

A PEV task receives the goal: *"Fetch this week's sales figures, analyse them, and notify the team."*

The orchestrator's plan:
1. Invoke the data-fetcher daemon and wait for its result — blocks until the daemon returns the sales figures
2. Analyse the returned data (orchestrator's own reasoning step)
3. Write a summary report to a project file
4. Signal the Slack notifier daemon to run in the background — the task completes immediately without waiting for delivery

The key insight: the daemons in this example are persistent, reusable agents. The Slack notifier can be triggered by any PEV task, by a schedule, or by a webhook — it's one piece of infrastructure serving many workflows.

---

## Project sync daemons

Every project has its own daemon, created automatically the moment the project is created — it explores the project's workspace and keeps `knowledge.eva` current. This is the *system* kind of daemon. You don't create or configure it yourself, and its Kind shows as a read-only "system (reserved)" badge if you ever open it. It doesn't appear in the Daemon Agents panel or fire on any schedule: it's manual-trigger-only by design, invisible to the scheduler. You control it entirely from the project itself — automatically at creation, or on demand via the project's **Sync now** button. See [What are Projects?](../05-projects/01-what-are-projects.md#automatic-project-sync) for what it actually does.

---

## Managing daemons

**Capabilities → Daemons** (the **Daemon Agents** list) shows your global daemons — those not assigned to any project — with their current status. Each card shows the daemon's name, description, lifecycle status, schedule in words, and last/next run times. Project-scoped daemons are not shown here; they appear in the project's **Daemons** section.

**Creating** — click **New Daemon**, fill in the system prompt and trigger message at minimum. Everything else has defaults.

**Or just ask EVA** — in any conversation, tell EVA what you want: *"Set up a daemon that checks my inbox every hour and summarises anything urgent."* EVA gathers the details it needs, shows you the full draft configuration, and saves it only after you confirm. The same conversational path also works for editing an existing daemon and for deleting one. EVA can set either kind of schedule — *"every weekday at 9am"* becomes a clock schedule with your time zone, and the approval prompt describes it in words. (When EVA sets a schedule, runs can be as close as one minute apart.)

**Editing** — click any daemon to open its config. All fields except the name are editable.

**Triggering manually** — **Trigger now** fires an immediate run regardless of schedule — unless a run is already going; see [One run at a time](#one-run-at-a-time).

**Pausing and resuming** — pause suspends auto-scheduling without deleting the daemon; resume restarts it from the current time.

**Cancelling a run** — if a daemon is currently running, you can stop it from the Activity tab or its page; a stop genuinely interrupts the run.

**Resetting failures** — clears the failure counter on a permanently-failed daemon so it can be resumed.

**Cloning** — creates a disabled copy of the daemon under a new name. Useful for creating variants. The clone starts disabled so it does not fire immediately.

**Webhooks** — generate a secret webhook URL for the daemon. External systems POST to this URL to trigger a run. The URL is shown once at creation and cannot be retrieved afterwards — if lost, delete and regenerate.

---

> **Next:** [What are Skills?](../10-skills/01-what-are-skills.md) — reusable structured procedures that give EVA a consistent methodology for recurring tasks.
