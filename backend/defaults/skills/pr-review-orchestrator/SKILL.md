---
name: pr-review-orchestrator
description: "Use when the user wants a change reviewed before it is merged: a pull request, a branch, a diff, uncommitted changes, 'review my changes', 'is this ready to merge'. Runs a structured review: scope the change, decide which specialist reviewers it needs, run them in parallel, have the serious findings challenged by an independent critic so false alarms are dropped, and report findings by severity with a clear verdict. Not for writing code (use sdlc-orchestrator) and not for finding the cause of a failure (use debug-orchestrator)."
license: MIT
allowed-tools: [read_file, read_file_range, list_files, find_files, search_files, shell, git_status, git_diff, git_log, http_get, memory_recall, project_artifact_read, delegate_to_agent, parallel_delegate, blackboard_read]
compatibility: "Needs the default agents code-review-agent, security-reviewer, testing-agent and critic (seeded for every user). Works best in agent and plan_execute modes."
trigger:
  type: keyword
  keywords: [pr review, review this pr, review the pr, review my pr, pull request, review the diff, review this diff, review my changes, code review, ready to merge, before i merge, can i merge]
metadata:
  type: orchestrator
  tier: workflow
  version: "1.0"
  subagents: [code-review-agent, security-reviewer, testing-agent, critic]
---

## PR review orchestrator

A review is only useful if the author can act on it. Three things make one worse than none:
a wall of nitpicks that hides the one real bug, a confident finding that turns out to be
wrong, and a verdict with nothing behind it. This workflow aims the right reviewers at the
change, makes the serious findings survive a challenge, and reports a short list the author can trust.

You run the workflow and own the verdict. The specialists read, run tests and report; **nobody
in this workflow edits the code under review.**

### The rules that do not bend

1. **Review the change, not the whole codebase.** Findings must point at lines the change adds or alters, or at something the change breaks elsewhere. Old problems are listed separately and briefly, not mixed in.
2. **Every finding has a file, a line, a severity and evidence.** A finding without evidence is a feeling; drop it or label it a question.
3. **Serious findings are challenged before they are reported.** A blocker that turns out to be a false alarm costs the author's trust in the next one.
4. **No silent approval.** Say what was not reviewed (generated files, binaries, files too large, areas outside the diff) and which checks were not run.
5. **Never post, push, merge or comment anywhere without being asked.** The report goes to the user. Anything that writes to an outside service waits for their yes.

### Match the effort to the change

- **Small and low-risk.** Up to about 3 files and 100 changed lines, none of them in the risk list (`checklists/risk-areas.md`), and the purpose is clear. One `code-review-agent` call, run the tests yourself with `shell`, and challenge only a blocker. Say in the report that you took the short path and why.
- **Anything else.** More files or lines, or any file in the risk list, or a new dependency: the full workflow below, with the reviewers in parallel.

When in doubt, use the full workflow.

### Steps are limited

Every step you take counts against the run's step limit, and a run that hits it stops and asks the user for more. So: read the phase files you are about to use together, in one step (several `read_file` calls in the same turn); get the diff once and pass it on instead of having each reviewer fetch it; and do not read a file twice.

### The phases

Read each phase file before you start that phase (together, as above).

| Phase | File | Who does it |
|---|---|---|
| 0 Scope | `phases/00-scope.md` | you |
| 1 Triage | `phases/01-triage.md` | you |
| 2 Review | `phases/02-review.md` | `code-review-agent`, `security-reviewer`, `testing-agent` in parallel |
| 3 Verify | `phases/03-verify.md` | `critic` |
| 4 Report | `phases/04-report.md` | you |

### Briefing a specialist

A specialist knows nothing about this conversation and cannot see the diff unless you give it.
Every task stands on its own and carries a `context` string with the diff (or the file list and
how to get the diff), the change's purpose in a sentence or two, the project's conventions if
you found any, and exactly what to return. Use the real argument names: `agent_name`, `task`,
`context`; for several at once, `parallel_delegate` with a `tasks` list (at most 5 at a time).
Use only agent names that exist.

### What EVA gives you here

- **Parallel reviewers.** `parallel_delegate` runs the reviewers at the same time; their results come back in its result. For long findings, ask each reviewer to write them to a file in its scratch folder and give the path; read the files with `read_file`.
- **Conventions.** `memory_recall` and `project_artifact_read` (files `knowledge` and `policies`) tell you what this project agreed on, so the review judges the code by the project's own rules.
- **A real check on tests.** `testing-agent` can run the existing suite against the change, which no read-only reviewer can.
- **An independent critic** that can read the changed files and try to refute a finding.
- **Reviewing automatically.** For a user who wants every new pull request reviewed, EVA can run this as a daemon fired by a webhook; offer it at the end, never set it up unasked (the `daemon-builder` skill does it).

### Closing

Use `templates/review-report.md` for the report. Open with the verdict, then the findings
that matter, then everything else.
