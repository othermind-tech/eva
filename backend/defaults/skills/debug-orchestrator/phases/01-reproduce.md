## Phase 1 - Reproduce

Goal: a command that fails the same way every time, and its output, saved word for word. Everything after this phase is judged against it.

1. **Run the failing command** with `shell` from the right folder. Compare the output with the symptom block from Phase 0. If it is different, say how; the difference is information.
2. **If it takes a long time** (a full test suite, a build, a server that has to start), start it with `background_process` (action `start`) and read it with `tail`, using its wait option, instead of blocking. If you have nothing else to do meanwhile, call `schedule_wakeup` so you are resumed when it finishes.
3. **If it fails only sometimes,** run it several times and record how often. A failure that appears 1 time in 5 needs a different kind of diagnosis (timing, shared state, order of tests) and you should tell the diagnostician that.
4. **If it will not fail,** do not carry on to a fix. Report what you ran, what differs from the user's situation (versions, environment variables, data, working folder), and ask for what you need. Reproducing is the single most important step: stop here.
5. **Reduce it if you can.** The smallest command or test that still fails (one test file, one function call, one request) makes every later phase faster and the evidence clearer.

### Output of this phase

- `REPRO`: the exact command and working folder.
- `REPRO_OUTPUT`: the failing output, trimmed to the relevant lines but never edited.
- How reliably it fails.
