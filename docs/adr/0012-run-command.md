# ADR 0012: A `run` command for any goal

- Status: accepted
- Date: 2026-12-18

## Context

Until now the agent could only be started from code or through the demo's fixed scenarios. With the
login-wall stop in the loop (ADR 0011), a model can be pointed at any start page without the command
needing safety rules of its own.

## Decisions

1. **`python -m browser_agent run "<goal>" --start-url URL`.** The start URL is required: choosing
   where to begin (a search engine, a guessed site) would be a planning feature of its own. Only
   full http(s) URLs are taken, so a run cannot be started on a local file. URLs with a user name or
   password are refused, because they would reach the trace and the model's prompt, and the agent
   never signs in.
2. **A finished run is reported as unverified.** A free-form goal has no `GoalCheck` (ADR 0004), so
   the command prints that the answer is the model's claim. It does not ask the same model to judge
   its own answer, which would look like verification without being it.
3. **Exit codes: 0 finished, 1 ended any other way, 2 nothing was run.** Code 2 covers arguments,
   settings, an unusable model server and a browser that cannot be launched. The server is checked
   before the browser starts, as in the demo. `needs_human` is 1, with the reason in the output.
4. **Traces stay opt-in (ADR 0005).** Pages of arbitrary sites can hold personal data, so nothing is
   written without `--trace-dir`.
5. **Typed text is not printed.** The step list shows the action kind and the model's reason, not
   the text of a `fill`, which can be something the executor refused as sensitive.
6. **Provider errors during a run are logged without a traceback.** `DecisionProviderError` messages
   already say what failed; other exceptions from a model keep their traceback.

## Consequences

- The command is tested as a process with real Chromium, the demo site and a localhost server that
  sends prepared replies. No language model has driven it yet.
- Goals cannot carry a check from the command line. Expected texts or a URL pattern as options would
  be a small addition, once live runs show which checks are useful.
