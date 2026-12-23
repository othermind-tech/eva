## Phase 1 - Triage

Goal: decide who needs to look at this, and what each should look at, so that effort goes where the risk is.

1. **Classify the changed files** with `checklists/risk-areas.md`: which touch authentication, user input, file or network access, queries, secrets, dependencies, configuration, concurrency, migrations, or public interfaces?
2. **Choose the reviewers.**

| Reviewer | When | Looks at |
|---|---|---|
| `code-review-agent` | always | correctness, design, error handling, readability, the project's own conventions |
| `security-reviewer` | any file in the risk list, any new dependency, any change to configuration or permissions | vulnerabilities and unsafe handling of input, secrets, files and requests |
| `testing-agent` | source changed (tests are not the only change) | runs the existing tests against the change, and says what the change adds that no test covers |

3. **Slice if it is large.** One reviewer per area, not one huge brief: for example the code reviewer once for `api/` and once for `core/`. Up to 5 tasks run at a time; if you have more, run them in rounds.
4. **Write each brief now** (next phase). Give each reviewer the part of the diff that is theirs, not a paraphrase.

### Output of this phase

The list of tasks: which agent, which files, what to look for. If a reviewer is not needed, say why in one line; the report will mention it.
