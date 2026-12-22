# ADR 0005: Run traces on disk

- Status: accepted
- Date: 2026-12-09
- Amended by: ADR 0014 (runs that crash or are interrupted are written too)
- Amended: 2026-12-22 (section 5: masking moved into the agent loop)

## Context

`AgentRun` holds every step in memory, but nothing survived the process: there was no way to look
at what a run saw and did afterwards, or to keep the evidence behind a goal verdict. The demo
entry point needs somewhere to point the user to.

## Decisions

### 1. One folder per run, named `<UTC start>-<goal slug>`

`20261209T081922Z-find-the-laptops-with-an-amd-ryzen`. The timestamp (UTC, second precision,
no colons) sorts folders by start time; the slug makes them recognisable. The slug is lowercase
ASCII letters, digits and single hyphens (accents folded, everything else dropped), at most 40
characters cut at a word boundary, and `run` when nothing is left. That keeps it safe on Windows
(no reserved characters or trailing dots; the timestamp prefix rules out reserved names like
`CON`) and keeps paths short. Two runs of the same goal in the same second get `-2`, `-3`, ...;
the folder is created with `mkdir(exist_ok=False)`, so concurrent writers cannot share a folder.

### 2. `run.json` is pydantic serialization of the agent's own models

`RunTrace` holds the goal, start URL, decision model name, start time, status, reason, answer,
data, final URL, duration and the `GoalVerdict` as they are; each step is a `TracedStep`, a
subclass of `StepRecord` that adds `screenshot` and `screenshot_error`. No parallel schema to keep
in sync, and `RunTrace.model_validate_json` reads a trace back. `format_version: 1` marks the
layout for future readers.

### 3. A screenshot after every recorded step, and `final.png`

The hook is the loop's `record`, so invalid answers, refused actions, `finish` and `ask_human`
steps get one too, and the file name in `run.json` matches the step index (`step-001.png`).
`final.png` is taken after the run ends; it is the only image for runs that stop before any
step (start page failed to load, CAPTCHA on the first page). Screenshots show the viewport, not
the full page, to keep them cheap and the same size.

### 4. Tracing never ends a run

Any exception from a screenshot is caught, logged and stored as `screenshot: null` plus
`screenshot_error` (exception type and first line). A run whose browser died still gets its
`run.json`. Creating the folder happens before the run and can raise (unwritable directory):
better to fail before acting than to act without the requested trace.

### 5. Masked values stay masked

The page already masks password, one-time-code and card fields in observations. A `fill` decision
still carries the text the model wanted to type, so the trace replaces it with `********` (in the
decision and in the action result) when the target was masked in the observation the decision was
made on, or when the executor refused the action as sensitive input. Nothing else from the page is
added to the trace.

Amended 2026-12-22: the masking (`mask_step`, now next to `StepRecord` in `decision/models.py`) is
applied by the agent loop before it keeps a step, not only by the trace writer. Until then the
returned `AgentRun.steps` still held the raw text of a refused fill, so any caller that printed,
logged or stored the run kept the very text the executor had refused to type. The trace writer
still applies it, for callers that record steps of their own; masking twice changes nothing.
Because the agent's executor never allows sensitive input, every fill into a masked field is
refused and ends the run with `needs_human`, so the masked text never reaches a later prompt.

### 6. Opt-in, off by default

`BrowserAgent(..., trace_dir=None)` writes nothing and behaves as before. With a directory, the
returned `AgentRun` carries `trace_dir`. `TraceWriter.for_settings(settings)` gives
`<artifacts_dir>/traces` for callers that want the configured artifacts location; the demo defaults
to `./traces` (git-ignored).

## Consequences

- `duration_ms` of a traced run includes the time spent taking screenshots.
- If the loop raises an unexpected exception, the folder keeps the step screenshots but has no
  `run.json`; only ended runs (any status) are written.
- `AgentRun.steps` holds the masked text too (since 2026-12-22). The model's own reply, which
  contains the text, is not kept anywhere by the agent; a provider or proxy that logs requests is
  outside its control.
- Traces are files; there is no viewer yet.
