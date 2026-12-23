## Phase 6 - Close the loop

Goal: the next time this error appears, it is a lookup, not a new investigation.

1. **Remember it.** `memory_store` one short fact: the error signature (the distinctive line of the message), the cause in one sentence, and the fix in one sentence. Keep it to what would help someone who sees the same error cold. Scope it to the project when the cause is specific to this code.
2. **Record it in the project.** If the conversation belongs to a project, `project_artifact_write` with `file` set to `errors` and `action` set to `append`: date, symptom, cause, fix, the test that guards it.
3. **Offer, do not do:**
   - A commit: if the user wants one, delegate to `git-agent` with the changed files and the cause as the message context.
   - A watch: if the failure could come back unnoticed (a flaky environment, a data-dependent error, a scheduled job), offer a daemon that runs `REPRO` on an interval and reports when it fails again. Only create it if the user agrees, and use the `daemon-builder` skill for that.
4. **Write the report** with `templates/debug-report.md`.

### Report honestly

Include what was not verified and anything you changed that the cause did not strictly require. If you stopped without a fix, the report is still worth writing: it is the evidence the next attempt starts from.
