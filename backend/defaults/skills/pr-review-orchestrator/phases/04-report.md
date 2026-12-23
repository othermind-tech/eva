## Phase 4 - Report

Goal: the author reads the first ten lines and knows what to do.

1. **Choose the verdict** from the verified findings:
   - **Request changes:** at least one `blocker`, or several `major` findings.
   - **Approve with comments:** only `minor` findings, questions and nits, or one or two `major` findings that are easy to fix and do not change the design.
   - **Approve:** nothing above a nit, tests pass, and the change does what its purpose says.
   - **Cannot judge:** the change could not be read in full, the tests could not be run, or the purpose is unclear. Say which, and what you would need.
2. **Write the report** with `templates/review-report.md`. Order: the verdict and the reason in two sentences; blockers and majors with file, line, evidence and the suggested fix; minor findings and questions; what was not reviewed or not run; what the critic dropped.
3. **Keep it short.** Findings the author can act on come first. Do not pad with praise or restate the diff. At most five nits, and only if they matter to the project's conventions.
4. **Offer, do not do:**
   - turning the findings into a fix: `sdlc-orchestrator` can do it, with the findings as its plan;
   - a description for the pull request: the `pr-description-writer` skill;
   - reviewing every new pull request automatically: a daemon fired by a webhook, set up with the `daemon-builder` skill;
   - posting the review as comments on the pull request: only if the user asks, and only through a tool call they approve.
