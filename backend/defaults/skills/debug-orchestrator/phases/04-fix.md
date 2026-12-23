## Phase 4 - Fix

Goal: the smallest change that removes the cause, and a test that proves it. Two specialists, in this order.

### 4a - a test that fails for the right reason (testing-agent)

```
delegate_to_agent(
  agent_name="testing-agent",
  task="Write ONE regression test that fails because of the cause described in the context and would pass once it is fixed. Run it and show that it fails, and that it fails with the symptom from the context (not for some other reason). Do not change any source file. If the project has a test layout, follow it.",
  context="CAUSE: ...\nEVIDENCE: ...\nREPRO: ...\nTEST RUNNER AND LAYOUT: <what Phase 0/1 showed>"
)
```

If a test cannot be written (a visual problem, an environment fault, something only reproducible by hand), say so, and use `REPRO` as the check instead. Do not invent a test that passes today.

### 4b - the change (coding-agent)

```
delegate_to_agent(
  agent_name="coding-agent",
  task="Make the smallest change that fixes the cause in the context. Change only what the cause requires: no refactoring, no unrelated clean-up, no new dependencies. Run the new test and the reproduction command and report the output. Report every file you changed and why.",
  context="CAUSE: ...\nEVIDENCE: ...\nTHE FAILING TEST: <path and name>\nREPRO: ...\nDO NOT CHANGE: <anything the user said is off limits>"
)
```

### Check the change before accepting it

Run `git_diff`. It should match the cause:

- Touches files the cause does not mention? Ask why before going on.
- Much larger than the cause suggests? That is a sign the cause is not the real one; go back to Phase 2.
- Edits the test to make it pass, or weakens an assertion? Reject it and say so.

### Output of this phase

The list of changed files, the diff summary, and the output of the new test and of `REPRO` after the change.
