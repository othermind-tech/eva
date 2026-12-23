## Phase 5 - Verify

Goal: show, with fresh output, that the original failure is gone and nothing else broke. "The agent said it works" is not verification.

1. **Run `REPRO` yourself** with `shell`, the same command as Phase 1. Compare with `REPRO_OUTPUT`. The failure must be gone, and for the right reason.
2. **Run the new test** and confirm it passes.
3. **Run the wider tests.** Delegate to `testing-agent`:

```
delegate_to_agent(
  agent_name="testing-agent",
  task="Run the project's existing test suite (or the part of it that covers the changed files) and report the numbers: passed, failed, skipped, and the exact names of any failure. Do not change any file. For any failure, say whether it also fails without the change (check by looking at the failure itself, do not stash or revert anything).",
  context="CHANGED FILES: ...\nTEST RUNNER: ..."
)
```

4. **Decide.**
   - Everything passes: go to Phase 6.
   - The original failure is still there, or the new test still fails: that is a **failed attempt**. Take the change out (`coding-agent`, or tell the user the changes can be rewound), write down what the attempt taught you, and go back to Phase 2 with it.
   - Something else now fails: treat it as a failed attempt too. A fix that breaks another test is not a fix.
5. **Count the attempts.** After the second failed attempt, stop. Report what is known, what was tried and why each attempt failed, and ask the user how to proceed.

### Output of this phase

The numbers (new test, `REPRO`, suite) and anything you could not run.
