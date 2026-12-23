## Phase 2 - Diagnose

Goal: a ranked list of causes, each with the evidence for it and the evidence against it. The specialist for this is `error-diagnostician`. It can read files and run commands to reproduce, but it does not edit anything.

### Simple case: one component, a clear error location

One call:

```
delegate_to_agent(
  agent_name="error-diagnostician",
  task="Find the root cause of the failure described in the context. Do not change any file. Return at most three candidate causes, most likely first. For each: the file and line or the setting, what you observed that supports it, what you observed that argues against it, and one cheap check that would confirm or rule it out. Run the reproduction command yourself first.",
  context="SYMPTOM: <the symptom block>\nREPRO: <command and folder>\nREPRO_OUTPUT: <the failing output>\nRECENT CHANGES: <git log and diff lines touching the area>\nRECALLED EARLIER DIAGNOSIS: <if any, labelled as unverified>"
)
```

### Hard case: several components, or the first answer is not convincing

Run up to three diagnosticians at once, each given a different angle, with `parallel_delegate`:

- **Recent change:** what in the last commits or the working-tree diff could produce exactly this output?
- **Data and configuration:** what input, setting, environment variable or stored state could differ between a working and a failing run?
- **Boundaries:** at each hand-off between components (caller to callee, program to database, service to service) what goes in and what comes out? Where does the first wrong value appear?

Each task carries the same symptom, `REPRO` and `REPRO_OUTPUT`, plus its own angle. Read the results with `blackboard_read` (slots `error-diagnostician:result`) if they are not returned inline.

### Reading the answers

- Prefer a cause that explains **all** the evidence, including the parts that look unrelated.
- A candidate with no observed support is a hunch; keep it only as a last resort.
- If two angles agree, that is strong. If they disagree, say so and keep both for the next phase.
- If every candidate needs a check you can run, run the cheapest one now with `shell` before moving on.

### Output of this phase

`CAUSE`: one or two sentences naming the place and the mechanism, followed by `EVIDENCE:` as bullets quoting what was observed (output lines, file and line, values). Keep the runner-up as `ALTERNATIVE`.
