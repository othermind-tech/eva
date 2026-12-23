## Phase 3 - Verify the serious findings

Goal: a blocker or major finding that is wrong costs the author's trust in every later review. Before reporting them, have an independent `critic` try to refute them. It has not seen the reviewers' reasoning, only the claim and the evidence, and it can read the changed files.

### Which findings go to the critic

- every `blocker` and `major`;
- any finding with confidence below 70;
- any finding only one reviewer reported on a risky area.

Minor findings and nits are not challenged; they are cheap to be wrong about. A failing test the `testing-agent` reported with its output is evidence already; it does not need a critic.

### How

Number the findings F1, F2, and so on. For each, give the claim, the file and line, the evidence the reviewer quoted, and what the change is for.

```
delegate_to_agent(
  agent_name="critic",
  task="Try to refute each numbered finding about a code change. Read the files named and check the claim against the code itself: is the line really reachable, is the input really untrusted, does something earlier in the code already prevent it, does the project's convention allow it? For each finding say whether it holds, is weakened (a real issue but smaller than claimed), is refuted, or cannot be verified from what you can read. End with the JSON verdict block you were given.",
  context="PURPOSE OF THE CHANGE: ...\nFINDINGS:\nF1 <file:line> <what> (severity, evidence)\nF2 ...\nFILES TO READ: <paths>"
)
```

For more than about six findings, split them across `parallel_delegate` calls. The verdict format is the one in the `adversarial-review` skill. Which model the critic runs on is a setting of the `critic` agent.

### Applying the verdicts

| Verdict | What you do with the finding |
|---|---|
| `holds` | Keep it as reported. |
| `weakened` | Keep it, with the critic's corrected wording and the lower severity it implies. |
| `refuted` | Remove it from the findings. Mention in the report how many were dropped and why, in one line. |
| `unverifiable` | Keep it only as a question to the author, never as a blocker. |

Review once; do not keep asking until the critic agrees. If you disagree with a verdict, say so and give the reason in the report.

### Output of this phase

The final findings list: each with its severity after the challenge and a mark if the critic weakened or could not verify it.
