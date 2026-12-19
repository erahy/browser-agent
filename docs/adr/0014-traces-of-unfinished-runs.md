# ADR 0014: Crashed and interrupted runs leave a trace

- Status: accepted
- Date: 2026-12-19
- Amends: ADR 0005 (its consequence that an unexpected exception leaves no `run.json`)

## Context

`run.json` was written only when the loop returned. An unexpected exception or Ctrl+C left a folder of
screenshots with no goal, no decisions and no reason: the runs most worth looking at had the least
evidence. With a real model, stopping a run that wanders off by hand will be common.

## Decisions

1. **Two trace-only statuses, `crashed` and `interrupted`.** `AgentRun.status` does not get them,
   because no `AgentRun` exists: the exception still goes to the caller unchanged. `format_version`
   becomes 2, since a reader of version 1 does not know these values; version 1 files still load.
2. **The reason says what the run was doing** (`crashed while performing step 2 (act click): ...`).
   The step in progress is not among `steps`, which hold only recorded ones.
3. **Only the first line of the exception is kept.** Playwright appends a call log that repeats the
   text of a `fill`, which the trace masks everywhere else.
4. **An interrupt awaits nothing.** The event loop is shutting down and a second Ctrl+C would cut the
   write short, so `run.json` is written synchronously and the final screenshot is skipped. After a
   crash the screenshot is tried for at most 5 seconds.
5. **Failing to write the trace is logged, never raised**, so it cannot replace the original error.
6. **`run` exits with 130 after Ctrl+C**, with one line instead of a traceback, and the trace folder in
   the log. A crash keeps its traceback: it is a bug in this package.

## Consequences

- A killed process (closed terminal, power loss) still leaves only screenshots.
- Ctrl+C while a finished run takes its final screenshot leaves no `run.json` either.
- An interrupted run carries no goal verdict, even when an earlier claim was rejected; that claim is a
  step with its `goal_check`.
- The interrupt tests raise a real SIGINT inside the process, on Windows and Linux. Sending Ctrl+C to a
  separate `run` process from a terminal is not tested.
