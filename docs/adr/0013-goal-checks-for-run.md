# ADR 0013: Goal checks for the `run` command

- Status: accepted
- Date: 2026-12-19
- Amends: ADR 0012 (a finished run was always unverified, exit code 0)

## Context

`run` could only report the model's claim, although the loop can already verify a claim and send a
rejected one back (ADR 0004, ADR 0007). Someone who starts a run often knows a fact that must be true
at the end, and a script that calls the command needs an exit code it can rely on.

## Decisions

1. **Three options that map to `GoalCheck`:** `--expect-url REGEX`, `--expect-text TEXT` and
   `--expect-answer TEXT`, the last two repeatable. There is no option for `finish.data`: its keys are
   chosen by the model for a free-form goal, so nobody could name them in advance.
2. **Exit code 0 requires a met check when one was given.** `not_met` and `unverifiable` are both 1:
   "could not be checked" is not success. Without a check nothing changes, including the note that
   the claim is not verified.
3. **The model is not told the expected values.** It gets the feedback of ADR 0007 after a rejected
   claim. Putting the expectations in the prompt would let it repeat an expected answer text without
   having found it. The command's help says so, because a person may assume otherwise.
4. **Bad expectations are usage errors (exit 2)**, found before the model server is contacted.

## Consequences

- The check is only as good as its facts. One that already holds on the start page is met by a model
  that does nothing, and the command does not detect that. (Changed on 2026-12-21: when every page
  criterion, URL and page text, already holds on the start page, the loop records a warning in
  `AgentRun.warnings` and the trace, and `run` prints it. It is a warning, not a refusal: an answer or
  data criterion can still make the check meaningful, and the exit code keeps its meaning.)
- A URL pattern is a regular expression run on the final URL without a time limit; it comes from the
  person who starts the command, not from a page or the model.
- Tested as a process with real Chromium and a localhost server with prepared replies; whether a real
  model makes use of the rejection is still unmeasured.
