## Phase 2 - Review

Run the reviewers from Phase 1 at the same time with `parallel_delegate`. Every task gets the diff (or the files and the commands to read it), the purpose, the rules found, and the same required reply format.

### The required reply format

Ask every reviewer to return findings as a list, one per item, with these fields and nothing vaguer:

```
- file: <path>
  line: <line or range in the new version>
  severity: blocker | major | minor | nit | question
  confidence: <0-100, how sure it is that this is a real defect>
  what: <the problem in one sentence>
  why: <what goes wrong and when>
  evidence: <the line quoted, or the command output, that shows it>
  suggestion: <the smallest change that would fix it>
```

`blocker` means it must not be merged as it is (data loss, security hole, broken behaviour, a failing test). `major` means a real defect that should be fixed first. `minor` is worth fixing. `nit` is taste; reviewers should return few of them and only if asked. `question` is something the reviewer cannot judge without the author.

### The three calls

```
parallel_delegate(tasks=[
  {"agent_name": "code-review-agent",
   "task": "Review the change in the context for correctness, design, error handling and the project's conventions. Review only what the change adds or alters, and what it breaks elsewhere. Do not edit any file. Return the findings in the required format, then one line saying what you did not look at.",
   "context": "PURPOSE: ...\nRULES: ...\nDIFF:\n<the diff or the commands to read it>\nREPLY FORMAT: <the block above>"},
  {"agent_name": "security-reviewer",
   "task": "Review the change in the context for security problems in the files and lines it changes: unsafe input handling, injection, authentication and authorisation, secrets, file and network access, new dependencies. Do not edit any file. Return the findings in the required format; say 'none found' for an area you checked and found clean.",
   "context": "PURPOSE: ...\nRISK FILES: ...\nDIFF:\n...\nREPLY FORMAT: ..."},
  {"agent_name": "testing-agent",
   "task": "Do NOT write or change any file. Run the project's existing tests against the change in the context and report the numbers and the exact name of any failure. Then say which behaviour the change adds or alters that no existing test covers, as findings in the required format (severity major or minor).",
   "context": "PURPOSE: ...\nCHANGED FILES: ...\nTEST RUNNER: ...\nREPLY FORMAT: ..."}
])
```

Leave out the reviewers Phase 1 ruled out.

### Collect

Read each result (returned inline, or with `blackboard_read` for the slots `code-review-agent:result`, `security-reviewer:result`, `testing-agent:result`). Merge the findings into one list. Where two reviewers report the same problem, keep one and note that two found it, which raises your confidence. Drop findings that do not point at the change.

### Output of this phase

One merged findings list, plus the test numbers and anything a reviewer said it did not look at.
