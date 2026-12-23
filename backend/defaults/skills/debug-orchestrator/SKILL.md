---
name: debug-orchestrator
description: "Use when something is broken and the cause is not known yet: an error message, a stack trace, a crash, a failing test, a command that used to work, behaviour that differs from what was expected. Runs a disciplined debugging workflow: remember what was seen before, reproduce, find the cause with specialist agents, challenge the diagnosis with an independent critic, fix with a test that fails first, verify, and record what was learned. Not for new features (use sdlc-orchestrator) and not for code review."
license: MIT
allowed-tools: [read_file, read_file_range, list_files, find_files, search_files, shell, git_status, git_diff, git_log, memory_recall, memory_store, project_artifact_read, project_artifact_write, delegate_to_agent, parallel_delegate, blackboard_read, background_process, schedule_wakeup]
compatibility: "Needs the default agents error-diagnostician, testing-agent, coding-agent, critic and git-agent (seeded for every user). Works best in agent and plan_execute modes."
trigger:
  type: keyword
  keywords: [debug, debugging, traceback, stack trace, stacktrace, root cause, bug, crash, crashes, crashing, failing test, test fails, broken, not working, error]
metadata:
  type: orchestrator
  tier: workflow
  version: "1.0"
  subagents: [error-diagnostician, testing-agent, coding-agent, critic, git-agent]
---

## Debug orchestrator

The usual way debugging goes wrong is a guess that gets applied before anyone knows the
cause, then a second guess on top of the first. This workflow makes the order fixed:
**see it fail, name the cause with evidence, have the cause challenged, change one thing,
prove it is fixed, remember it.** You run the workflow and make the decisions; the
specialists do the reading, the testing and the editing.

### The rules that do not bend

1. **No fix before the failure has been seen.** If you cannot reproduce it, you do not yet have a bug to fix. Say so and ask for what is missing.
2. **No fix before the cause is written down with its evidence.** "Probably X" is not a cause. A cause is a statement that names a place in the code or the environment and cites what was observed.
3. **One change at a time.** Never bundle a second fix into the first. If the first one did not work, take it out before trying anything else.
4. **Two failed fixes end the run.** After the second, stop guessing: report what is now known and ask the user. A third attempt without new information is a coin toss.
5. **Say what you did not check.** A fix verified only by "it looks right" is reported as unverified.

### Match the effort to the failure

- **Plain cause.** The error message names the exact thing, one look at the file confirms it, and the fix is a line or two (a misspelt name, a key that does not match, a missing import). Take the short path yourself, without delegating or challenging: reproduce (Phase 1), make the one change and add or run a test that fails before and passes after (Phases 4 and 5), and remember it (Phase 6). Say in the report that you took the short path and why.
- **Anything else.** Several components involved, a cause that is not where the error points, an intermittent failure, something that broke after a change nobody made, or a failure that survived one fix: run the whole workflow below.

When in doubt, run the whole workflow. Never take the short path for a failure you have already failed to fix once.

### Steps are limited

Every step you take counts against the run's step limit, and a run that hits it stops and asks the user for more. So: read the phase files you are about to use together, in one step (several `read_file` calls in the same turn), not one per step; hand a whole phase to a specialist instead of doing many small reads yourself; and do not read a file twice.

### The phases

Read each phase file before you start that phase (together, as above). On the full workflow do not skip a phase; if the user asks you to,
say what the skipped phase protects against and let them decide.

| Phase | File | Who does it |
|---|---|---|
| 0 Intake | `phases/00-intake.md` | you |
| 1 Reproduce | `phases/01-reproduce.md` | you (long runs go to a background process) |
| 2 Diagnose | `phases/02-diagnose.md` | `error-diagnostician`, in parallel for hard cases |
| 3 Challenge | `phases/03-challenge.md` | `critic`, an independent second opinion |
| 4 Fix | `phases/04-fix.md` | `testing-agent` writes the failing test, `coding-agent` makes the change |
| 5 Verify | `phases/05-verify.md` | `testing-agent`, you |
| 6 Close the loop | `phases/06-close.md` | you, `git-agent` if the user wants a commit |

### Briefing a specialist

A specialist knows nothing about this conversation. Every call to `delegate_to_agent` (or each
item of `parallel_delegate`) carries a `task` that stands on its own and a `context` string with
the evidence: the exact error text, the reproduction command and its output, the files involved,
what has already been ruled out. Use the real argument names: `agent_name`, `task`, `context`.
Use only agent names that exist; a misspelt name quietly creates an unrelated agent.
For a long result (a log excerpt, a trace, a list of suspects), ask the specialist to write it to a file in its
scratch folder and give the path; read the file with `read_file`.

### What EVA gives you here

- **Memory.** `memory_recall` finds an earlier diagnosis of the same error; `memory_store` leaves one for next time.
- **The project's error log.** `project_artifact_read` with `file` set to `errors` shows what this project has hit before; `project_artifact_write` records the new one.
- **Background work.** A slow reproduction or test run goes to `background_process`; when you have to wait, `schedule_wakeup` resumes you when it is done instead of polling.
- **Independence.** The critic is a saved agent with its own model setting. If the user has given it a different model or provider (Agents panel), the second opinion does not share your blind spots; a `model` argument in the call would be ignored, so do not rely on one.
- **Undo.** Every file a specialist changes is tracked, so a fix that made things worse can be rewound; tell the user this when you report a failed attempt.

### Closing

Use `templates/debug-report.md` for the final report to the user: what was wrong, the evidence,
what was changed, how it was verified, what was not checked, and what was remembered.
