# ADR 0003: Decision model contract and the agent loop

- Status: accepted
- Date: 2026-12-07

## Context

The action layer (ADR 0002) can execute and verify one action. The agent now needs a loop that
repeatedly asks "something" for the next step and carries it out, and that something will be an
LLM. No LLM provider is configured in this environment, and tests must be deterministic, so the
loop has to be built and tested against a contract a real provider can implement later.

## Decisions

### 1. One decision per turn: `act`, `finish` or `ask_human`

The model answers with exactly one `Decision`, a discriminated union validated by pydantic:
`act` (one typed `Action` and a reason), `finish` (answer and structured data) or `ask_human`
(reason). One action per turn keeps every action paired with the observation it was chosen
from, which is what makes stale-id detection (ADR 0002) meaningful. Multi-action plans can come
later as an explicit planning step, not as batches the loop executes blind.

`ask_human` is a first-class answer so the model has a sanctioned way to stop at a login,
CAPTCHA, payment or missing information instead of improvising.

### 2. Invalid answers are data, provider failures end the run

`parse_decision` turns a validation failure into `InvalidDecisionError`. The loop records it as
a failed step (shown to the model on the next turn) and continues, because a model that produced
one malformed answer usually recovers when told what was wrong. Any other exception from the
model (network, auth, exhausted script) ends the run with `model_error`: the loop cannot fix a
provider that is down.

### 3. The loop owns the safety stops, not the model

- A page whose observation signals a CAPTCHA stops the run with `needs_human` *before* the model
  is asked, so no model, however it is prompted, gets a turn on a CAPTCHA page.
- An action result that requires a human (`captcha_blocked`, `sensitive_input_blocked`) stops
  the run with `needs_human`.
- A login wall (visible password field) does not stop the run: many goals pass through pages
  with a sign-in form. The prompt flags it and the model must use `ask_human` if it needs to
  sign in; the executor refuses to type into password fields regardless (ADR 0002).
  *Superseded by ADR 0011: the loop now stops at a visible password field like at a CAPTCHA.*

### 4. Two limits: a step budget and consecutive failures

`BROWSER_AGENT_MAX_STEPS` bounds decisions per run. `BROWSER_AGENT_MAX_CONSECUTIVE_FAILURES`
stops a run that keeps failing (invalid answers, refused actions, timeouts, navigation errors);
any successful step resets the count, so a run that recovers is not punished for early mistakes.

### 5. Errors that raise in the action layer are recovered by re-observing

Action timeouts and navigation errors raise (ADR 0002). The loop records them as failed steps
and observes the page again, so the next decision sees the page as it really is. Only if that
observation also fails does the run end with `browser_error`.

### 6. `finish` is a claim

`AgentRun.status == "finished"` means the model reported success. Checking the answer against
the goal (and against the final page) is the next milestone; until then the docs and the
`succeeded` property say "reported", not "verified".

### 7. Deterministic scripted model, with context-dependent steps

Agent ids are assigned at observation time, so a fixed script cannot hard-code them. Script steps
may be functions of the `DecisionContext`; `element_id(ctx, name=...)` finds the one matching
element, the same lookup a model does when it reads ids from the prompt. Raw dict steps go
through `parse_decision`, so scripts also exercise the invalid-answer path.

## Consequences

- A real provider only has to implement `decide(context)`: render the context with
  `render_context` and `SYSTEM_PROMPT`, request JSON matching `decision_json_schema()`, and call
  `parse_decision` on the answer.
- Decision, context and step models live in `browser_agent.decision`, separate from
  `browser_agent.agent`, so providers do not import the loop.
- Step history is in memory (`AgentRun.steps`); exporting it as a trace file is still open.
