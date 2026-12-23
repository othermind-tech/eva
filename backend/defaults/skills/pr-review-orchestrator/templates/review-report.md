## Review of <branch, pull request or "uncommitted changes">

**Verdict:** request changes | approve with comments | approve | cannot judge
<two sentences: why, and the one thing the author should do first>

**The change:** <purpose in one sentence> - <n files, +a / -r lines>

### Blockers and majors
| # | File:line | Problem | Evidence | Suggested fix |
|---|---|---|---|---|
| 1 | <path:line> | <one sentence> | <quoted line or output> | <smallest change> |

### Minor findings and questions
- <path:line> - <finding or question> (<severity>)

### Tests
<n passed, n failed, n skipped; names of any failures; what the change adds that no test covers>

### Not reviewed or not run
- <files skipped and why; checks that could not run; areas outside the diff>

### Review process
- Reviewers: <code-review-agent, security-reviewer, testing-agent - and any left out, with the reason>
- Challenged by an independent critic: <n findings; n kept, n weakened, n dropped as false alarms, n unverifiable>
