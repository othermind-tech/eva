## Debug report

**Problem:** <one sentence, the symptom as the user would describe it>

**Status:** fixed and verified | fixed, partly verified | not fixed (stopped after N attempts) | could not reproduce

### What was wrong
<the cause in one or two sentences: the place and the mechanism>

**Evidence**
- <observed output line, file and line, value>
- <...>

### How it was checked
- Independent challenge of the diagnosis: <holds | weakened (caveat) | refuted once, then ...>
- Alternatives ruled out: <what and why>

### What was changed
| File | Change | Why |
|---|---|---|
| <path> | <what> | <how it follows from the cause> |

### Verification
| Check | Before | After |
|---|---|---|
| Reproduction command | <failing output, one line> | <passing output, one line> |
| New regression test | fails (<reason>) | passes |
| Existing tests | <n passed, n failed> | <n passed, n failed> |

### Not checked
<what was not run, not reproduced, or not covered, and why>

### Remembered
<what was saved to memory and to the project's error log; any watch or commit offered>
