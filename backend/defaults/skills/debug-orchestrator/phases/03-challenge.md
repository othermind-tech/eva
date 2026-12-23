## Phase 3 - Challenge the diagnosis

Goal: find out whether the cause you wrote down is the whole story before anyone changes code for it. A diagnosis that fits the first error message is the most common wrong diagnosis. The `critic` agent reads the evidence without having seen your reasoning, and tries to break it.

It is read-only: it reads files and searches, it does not run commands or edit. So give it what it needs to check by reading.

### How

Number the statements you rely on, one per line:

```
F1  The failure is caused by <CAUSE>.                       source: <file:line or output line>
F2  <anything else you assumed, e.g. "the test fails before the change in X was made">   source: <...>
F3  The alternative <ALTERNATIVE> does not explain <observation>.   source: <...>
```

Then:

```
delegate_to_agent(
  agent_name="critic",
  task="Try to refute these numbered claims about a software failure. For each, say whether the evidence holds, is weakened, is refuted or cannot be verified, and why. Name anything the evidence does not show that the claim needs. End with the JSON verdict block you were given.",
  context="<the numbered claims>\nSYMPTOM: ...\nREPRO_OUTPUT: ...\nFILES TO READ: <paths>"
)
```

The critic answers with a JSON verdict block per claim (`holds`, `weakened`, `refuted`, `unverifiable`), in the format described by the `adversarial-review` skill. Which model it runs on is a setting of the `critic` agent, not of the call.

### Applying the verdicts

| Verdict on the cause | What you do |
|---|---|
| `holds` | Go to Phase 4. |
| `weakened` | State the caveat, run the cheap check it suggests, then go to Phase 4. |
| `refuted` | The cause is wrong. Go back to Phase 2 with what the critic found; this does **not** count as a failed fix. |
| `unverifiable` | Get the missing evidence (read the file, run the check). Do not fix on an unverified cause. |

### Rules

- Challenge once per diagnosis. Do not keep asking until the critic agrees.
- Skip this phase only when the cause is a plain fact in the error text (a typo in a name, a missing file the message names) and say that you skipped it and why.
- If you disagree with a verdict, say so and give the reason; never drop it silently.
