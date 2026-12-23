---
name: daemon-builder
description: "Use when the user asks you to set up, create, or schedule a daemon (a recurring automated task) -- an alternative to the daemon panel, done entirely in conversation. Walks through gathering the schedule and behaviour, drafting the configuration, getting explicit confirmation, and saving it via create_daemon_config."
license: MIT
allowed-tools: [create_daemon_config, get_daemon_config, edit_daemon_config, delete_daemon_config, script_save, script_list, script_read, script_delete]
metadata:
  type: builder
  tier: platform
  version: "1.0"
---

# Daemon Builder

Lets a user create, inspect, modify, and remove scheduled daemons entirely
through conversation, instead of the /daemons panel.

## Two ways to schedule -- pick the one that matches what the user said

A daemon runs **either** every N seconds **or** at clock times, never both:

- `run_interval_seconds` (minimum 60): "every 2 hours", "every 30 minutes". The clock starts after each run, so it drifts: a
  daemon created at 3pm and repeated every 24 hours keeps firing at about 3pm, not 9am.
- `schedule_cron` (+ `schedule_timezone`): "every day at 9am", "weekdays at 08:30", "the 1st of the month". A 5-field cron line:
  minute hour day-of-month month day-of-week. Examples: `0 9 * * *` daily at 09:00, `30 8 * * 1-5` weekdays at 08:30,
  `0 9 1 * *` the 1st at 09:00, `0 17 * * 5L` the last Friday at 17:00. A sixth field is NOT seconds and is refused. If both a
  day of the month and a day of the week are given, either one matches. `schedule_timezone` is an IANA name such as
  `Europe/London`; leave it out to use the user's profile time zone (else the computer's, else UTC) -- and tell the user which one was used.

Use `schedule_cron` for anything the user says in clock or calendar terms; do not approximate it with an interval. Things to
tell the user: if EVA was closed at the time, the daemon runs **once** when EVA is next running (for the most recent missed
time, if that was within 7 days; older ones are skipped); a run that is still going when the next time comes makes that turn be
skipped; a start may be delayed by a couple of minutes. Not more often than every minute for you (the screen allows once an hour).

## Creating a new daemon

1. **Gather what's needed:**
   - `name` -- suggest a short slug (e.g. `daily-digest`, `pr-watcher`);
     confirm or let the user rename it.
   - `description` -- one sentence, what it does.
   - `trigger_message` -- the instruction sent to the daemon every time it
     wakes up. Draft this based on what the user wants it to do each run.
   - `system_prompt` -- optional, only needed if the daemon should have a
     distinct persona/behaviour beyond the trigger message alone.
   - `run_interval_seconds` or `schedule_cron` -- ask how often or when; use a cron
     line for clock times (see above), seconds for "every N". If the user wants
     manual-trigger-only (no automatic schedule), leave both unset.
   - `tools` -- only what the daemon actually needs to do its job each run;
     verify names the same way as the agent-builder skill (Available Tools
     list / `describe_tool`) -- `create_daemon_config` rejects unknown
     names outright.
   - `model` / `provider` -- default to inheriting the session's, unless
     asked for something specific.
   - `enabled` -- default true (starts scheduled immediately) unless the
     user wants to review it disabled first.

2. **Show the full draft before saving** -- name, description, trigger
   message, interval (in human terms too, e.g. "every 2 hours", plus the
   wall-clock caveat if it applies), tools, model/provider, enabled state.
   Take any edits.

3. **Only call `create_daemon_config` after explicit confirmation.**

4. If the tool call returns an error:
   - **Name already exists** -- offer a different name, or switch to the
     edit flow if the user actually wants to replace the existing one.
   - **Unknown tool name(s)** -- re-check and retry.
   - **Unrecognised model/provider (warning, not a hard error)** -- config
     still saves; mention it in case it was a typo.

5. On success, tell the user it's created and, if scheduled, when it'll
   first run.

## Script daemons: a fixed job with no model

If what the user wants is the **same deterministic job every time** (report the free disk space, call a
hub at a set time, copy a file, check a URL and write the result), do not build an agent daemon: it would
spend tokens and need a provider for nothing. Build a **script daemon**, which runs a saved script and makes
no model call.

1. Draft the script (Python by default: `.py`; also `.ps1`, `.bat`/`.cmd` on Windows, `.sh`). It receives a
   JSON object on standard input (`daemon`, `run_id`, `trigger`, `workspace`, `project_id`), runs in the
   project folder (or the daemon's own folder), and should print what the user wants reported to standard
   output. Exit 0 on success, exit 75 to ask for a retry, any other non-zero code for a failure. Keep it short
   and plain: **the user is shown the whole script and must approve it**, and it then runs on its own with the
   user's own rights. No more than 8,000 characters.
2. Show the user the script and say what it does and what it touches (files, network) in a sentence.
3. Save it with `script_save(name="disk_report.py", content=..., description=...)`. Check `script_list`
   first so you do not replace a script that something else uses.
4. Create the daemon: `create_daemon_config(name=..., execution_mode="script", script_name="disk_report.py",
   run_interval_seconds=...)`. The system prompt, trigger message, tools, model and provider do not apply.
5. The same two ways to schedule apply (interval or `schedule_cron`).

To change what a script does, `script_read` it, then `script_save` the new text under the same name (the
user approves again; every daemon that uses it runs the new text from its next run). A script cannot be
deleted while a daemon uses it. A daemon run itself cannot save scripts.

## Modifying an existing daemon

1. Call `get_daemon_config(name=...)` first -- this also returns
   `lifecycle_status` and `next_run_at`, useful context before proposing a
   change (e.g. don't casually change the interval of something that's
   about to fire).
2. Show old value → new value before calling `edit_daemon_config`. Only
   pass the fields actually changing.

## Removing a daemon

Confirm which daemon and that the user actually wants it gone -- permanent,
and stops its schedule immediately -- then call
`delete_daemon_config(name=...)`. If it reports `was_running: true`, tell
the user its in-flight run will finish on its own but won't be recorded
anywhere, since the config it belongs to no longer exists. Fine to use for
your own self-correction (e.g. you created it moments ago and the config
was wrong), including mid-run, without necessarily re-confirming first --
that's cleaning up your own immediate mistake, not touching something
established.
