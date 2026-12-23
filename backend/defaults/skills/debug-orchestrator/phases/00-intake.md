## Phase 0 - Intake

Goal: know exactly what "broken" means, and what is already known about it, before touching anything.

1. **Write the symptom down in one block.** Copy the error text exactly (do not paraphrase it), the command or action that produced it, what was expected, what happened instead, and when it last worked if the user knows. If any of these is missing and you cannot find it yourself, ask the user once, in one message, for all of it.
2. **Check what is already known.**
   - `memory_recall` with the key words of the error message: has this been diagnosed before? A recalled diagnosis is a lead, not an answer; it still has to be reproduced.
   - `project_artifact_read` with `file` set to `errors`: has this project recorded the same failure?
3. **Look at what changed.** `git_log` for the last commits touching the files named in the error, and `git_diff` for uncommitted changes. Most bugs sit in the most recent change near the failure.
4. **Say back what you will do, in one sentence,** and which files or commands are involved. Do not start fixing.

### Output of this phase

A short note you keep for the later briefs: the symptom block, any recalled diagnosis, the recent changes that touch the failing area.
