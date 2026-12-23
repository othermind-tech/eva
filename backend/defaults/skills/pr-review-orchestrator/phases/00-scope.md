## Phase 0 - Scope

Goal: know exactly which change is being reviewed, and have its diff in hand.

1. **Find the change.** Ask once, in one message, only for what you cannot find yourself.
   - Uncommitted work: `git_status`, then `git_diff` (add `cached` for staged changes).
   - A branch against its base: `git_diff` with `ref` set to the range, for example `main...my-branch`; if that is refused, run `git diff <base>...<branch>` with `shell`. `git_log` shows the commits in it.
   - A pull request link: for a public repository, `http_get` on the link with `.diff` added at the end returns the diff. A private repository or a missing token means you cannot read it; ask for the branch name or a local checkout instead.
2. **Measure it.** How many files, how many added and removed lines (`git diff --stat` through `shell` is enough). Note files that should not be reviewed line by line: lock files, generated code, build output, minified files, binaries, snapshots. List them as skipped and say why.
3. **Understand the purpose.** The pull request description or the commit messages say what the change is meant to do. If neither exists, say in one sentence what you think it does and let the user correct you. A reviewer who does not know the purpose can only review style.
4. **Look up the project's rules.** `memory_recall` for conventions and past review decisions; if the conversation belongs to a project, `project_artifact_read` with `file` set to `knowledge` and to `policies`.
5. **Too big to review well?** Past roughly 15 files or 800 changed lines, say so and propose reviewing it in slices (by folder or by commit). A review of an oversized change is shallow whatever you do.

### Output of this phase

`CHANGE`: how the diff was obtained and the commands to get it again. `PURPOSE`: one or two sentences. `SIZE`: files and lines. `SKIPPED`: files not reviewed and why. `RULES`: the conventions found, or "none found".
