# Project Status: browser-agent

Last updated: 2026-12-09 (session 5)

## Objective

An autonomous browser agent that takes a natural-language goal, plans it, and drives a real
Chromium browser through observe → act → verify → recover until the goal is confirmed. It never
bypasses CAPTCHA, authentication or access controls; it stops and asks a human instead. Demos and
tests run against a local demo site, not fragile third-party websites.

## Current architecture

```
src/browser_agent/
  config.py         BrowserSettings (BROWSER_AGENT_* env vars, validated)
  errors.py         BrowserAgentError hierarchy (launch, navigation, timeout, screenshot)
  demo_server.py    serves demo_site/ on an ephemeral 127.0.0.1 port (background thread)
  browser/          BrowserSession lifecycle, NavigationResult, DialogEvent/PageErrorEvent
  observation/      observe.js (runs in page), PageObservation models (with per-page
                    document_id), observe_page()
  actions/          Action models (discriminated union on kind), ActionExecutor (target.js
                    pre-checks, navigation tracking), ActionResult, verify_action()
  decision/         Decision (act / finish / ask_human), DecisionContext, StepRecord,
                    DecisionModel protocol, parse_decision, prompt rendering,
                    ScriptedDecisionModel + element_id (deterministic, not an LLM)
  agent/            BrowserAgent.run(goal, start_url): observe -> decide -> perform -> record,
                    step budget, consecutive-failure limit, CAPTCHA hand-off; AgentRun with an
                    optional GoalVerdict
  evaluation/       GoalCheck (url regex, page texts, answer texts, exact finish.data values),
                    verify_goal -> GoalVerdict (met / not_met / unverifiable, per criterion)
  tracing/          TraceWriter: per-run folder <UTC start>-<goal slug>, step-NNN.png after
                    every recorded step, final.png, run.json (RunTrace / TracedStep)
  scenarios.py      3 demo scenarios (goal, start page, GoalCheck, scripted solution)
  demo.py           python -m browser_agent.demo: all scenarios, scripted, traced, exit 0/1
demo_site/          static laptop shop: catalog, 6 detail pages, search, sign-in, alert, CAPTCHA marker
```

Key design (see `docs/adr/0001-architecture-and-observation-model.md`):
- Elements are targeted by an agent-stamped `data-agent-id` (`e1`, `e2`, …), stable across
  observations of the same page and never reused, so stale ids fail instead of mis-targeting.
- HTTP 4xx/5xx are data on `NavigationResult`; timeouts and network failures are typed exceptions.
- Dialogs are dismissed (beforeunload accepted) and recorded so they never hang the agent.
- Sensitive input values (password, one-time code, card fields) are masked inside the page.
- (ADR 0002) Element-level refusals (stale observation, missing/hidden/disabled/non-editable
  element, missing option, sensitive input, CAPTCHA) are a failed `ActionResult`; action
  timeouts, failed navigations and unexpected Playwright errors raise. A per-page
  `document_id` makes ids from an old page fail as stale instead of hitting a new element.
- (ADR 0003) One decision per turn; invalid answers are recorded failed steps, provider errors
  end the run; the loop (not the model) stops on CAPTCHA pages and human-required action
  results; `finish` is a claim.
- (ADR 0004) Goal checks are literal facts written in advance; the page the model finished on is
  verified; the verdict is separate from the run status (`goal_met` vs `succeeded`).
- (ADR 0005) Traces are opt-in (`trace_dir`), pydantic dumps of the agent's own models, never end
  a run on a screenshot failure, and mask `fill` text aimed at masked or refused fields.

## Milestones

| # | Roadmap step | Status |
|---|---|---|
| 1 | Repository setup and architecture | Done |
| 2 | Browser lifecycle management | Done |
| 3 | Playwright integration | Done |
| 4 | Page observation | Done (main frame only) |
| 5 | Browser action abstraction | Done (click, fill, select, check/uncheck, scroll, submit, press, navigate, back) |
| 6 | Goal and task planning | Partial (per-step decisions via DecisionModel; no explicit up-front plan; no LLM provider) |
| 7 | Action execution loop | Done (observe -> decide -> act -> record, step budget, failure limit; scripted model only) |
| 8 | State verification | Done for actions (change report) and goals (GoalCheck verdicts); no LLM judge for open-ended goals |
| 9 | DOM-based interaction | Done (data-agent-id targeting with live pre-checks) |
| 10 | Error recovery | Partial (failed steps fed back to the model, re-observe after raised errors, failure limit; no strategies) |
| 11 | Execution traces | Done (run.json + PNG per step via `trace_dir`; no viewer) |
| 12 | Goal completion evaluation | Done (GoalCheck / verify_goal wired into BrowserAgent.run) |
| 13 | Reproducible demo scenarios | Partial (3 scenarios with checks and scripted solutions, `python -m browser_agent.demo`; no layout-change or slow-page scenarios) |
| 14 | Documentation and deployment | Partial (README, ADRs 0001-0005; no Docker) |

Delivery schedule position: Week 1 (Foundations, Dec 3–9). Ahead of plan (goal verification was
planned for Week 4). The missing piece for an end-to-end demo with a real model is an LLM
provider, which is blocked on a key or a local model server.

## Completed tasks

- 2026-12-03: project tooling (hatchling, ruff, mypy strict, pytest + pytest-asyncio), config,
  error hierarchy, BrowserSession, navigation results, dialog and page-error capture,
  screenshots, page observation with login-wall and CAPTCHA signals, local demo site and server.
- 2026-12-04: action layer: typed action models with `parse_action()` for model tool calls,
  `ActionExecutor` with live target pre-checks, stale-observation detection, navigation
  tracking for submits/Enter, sensitive-input and CAPTCHA refusals (human hand-off), typed
  errors, `ActionResult`, post-action `verify_action()` change report, ADR 0002.
- 2026-12-07: `decision` package (typed decisions, `parse_decision` with readable errors,
  `decision_json_schema`, `DecisionContext`/`StepRecord`, `DecisionModel` protocol, compact
  prompt rendering with masked values, `ScriptedDecisionModel` with context-dependent steps and
  `element_id`), `BrowserAgent` loop with `AgentRun` statuses, `max_steps` and
  `max_consecutive_failures` settings, ADR 0003.
- 2026-12-08: `evaluation` package (`GoalCheck` with validated criteria, `verify_goal` with
  per-criterion results, `unverifiable` for truncated pages or missing observations, strict JSON
  equality for data), `BrowserAgent.run(..., check=...)` attaches a `GoalVerdict` (runs without a
  finish claim are `not_met`), `AgentRun.goal_met`, `scenarios` module with three scenarios and
  scripted solutions that read results from the page, ADR 0004.
- 2026-12-09: `tracing` package (`TraceWriter`, `RunTraceRecorder`, `RunTrace`/`TracedStep`,
  Windows-safe bounded slugs, collision suffixes, screenshot failures recorded, sensitive `fill`
  text masked), `BrowserAgent(trace_dir=...)` and `AgentRun.trace_dir`, `python -m
  browser_agent.demo` (all scenarios, scripted, traced, exit 0/1), README demo section with real
  output, ADR 0005.

## Remaining tasks

- A real LLM provider behind `DecisionModel` (OpenAI-compatible HTTP first; needs an API key or
  a local server, neither available in this environment).
- Feed a `not_met` verdict back to the model as a recovery step instead of ending the run.
- Explicit planning, recovery strategies, a trace viewer.
- Demo scenarios (task collection), more demo pages (changed layouts, slow pages, multi-step forms).
- Docker setup.

## Known bugs and limitations

- `AgentRun.steps` keeps the raw text of a `fill` the executor refused as sensitive input; only
  the trace masks it. A run that raises an unexpected exception leaves step screenshots but no
  `run.json`. Traced `duration_ms` includes screenshot time.

- Observation covers the main frame only; iframes are checked only for CAPTCHA markers;
  shadow DOM is not traversed.
- Accessible names are approximated, not the full accessible-name algorithm.
- Launch-failure cleanup in `BrowserSession.start()` is not covered by a test.
- Only headless mode has been exercised.
- Demo sign-in is intentionally not implemented (the page says so).
- Popups/new tabs opened by an action are not followed; navigations started later than one
  animation frame after an action (e.g. timers) are not waited for.
- Elements hidden with `opacity: 0` (custom-styled checkboxes) count as not visible.
- `select` picks a single option; some Playwright error mappings rely on message text.
- Verification lists hidden elements as "removed" unless `include_hidden` is used.
- The loop observes with default limits (visible elements only, capped text); `include_hidden`
  and observation limits are not configurable per run yet.
- `AgentRun.status == "finished"` means "reported by the model"; only `goal_met` (with a check)
  means verified. Goal checks are literal: substrings can over-match ("1 result" is inside
  "11 results") and free-form answers are not judged.
- A login wall does not stop the run by itself; it relies on the model choosing `ask_human`
  (the executor still refuses to type into password fields).

## Test status

2026-12-09: `pytest` 178 passed (60 real headless Chromium tests, 4 of them tracing/demo);
`ruff check`, `ruff format --check`, `mypy src` (strict, 28 source files) clean;
`python -m browser_agent.demo` exits 0 with 3 of 3 goal checks met.

2026-12-08: `pytest` 157 passed (56 real headless Chromium tests; the 9 scenario tests were also
run 3 more times without failures); `ruff check`, `ruff format --check`, `mypy src` (strict, 25
source files) clean. Both README examples were run and print what their comments say.

2026-12-07: `pytest` 124 passed (47 real headless Chromium tests, 11 of them agent-loop runs);
`ruff check`, `ruff format --check`, `mypy src` (strict, 22 source files) clean. Both README
examples were run.

2026-12-04: `pytest` 90 passed (36 real headless Chromium tests, 17 of them action tests,
which were also run 6 times in a row without failures); `ruff check`, `ruff format --check`,
`mypy src` (strict, 15 source files) clean.

2026-12-03: `pytest` 48 passed (19 real headless Chromium tests, marker `browser`);
`ruff check`, `ruff format --check`, `mypy src` (strict) all clean.
Playwright 1.65.3, Chromium build 1255, Python 3.14 on Windows 11.

## Important architectural decisions

- ADR 0001: data-agent-id stamping over raw selectors; local demo site over live websites;
  detection-only stance on CAPTCHA/login (hand off to a human, never bypass).
- ADR 0002: element-level refusals are data, timeouts/navigation failures raise.
- ADR 0003: one decision per turn; loop-owned safety stops; step budget + consecutive-failure
  limit; `finish` is a claim.
- ADR 0004: literal goal checks written in advance, three verdicts with failure first, verdict
  kept apart from run status, scenarios in the package with scripted solutions.

## Recommended next tasks

1. OpenAI-compatible `DecisionModel` provider (tested with a mocked transport until a key or a
   local server is available), then run the scenarios with it through the demo entry point.
2. Feed a `not_met` verdict back to the model as a recovery step.
3. More demo-site scenarios (changed layouts, slow pages, multi-step forms).

## Exact next step

Add `browser_agent/decision/openai_compat.py`: a `DecisionModel` that sends `SYSTEM_PROMPT` +
`render_context(ctx)` to an OpenAI-compatible `/chat/completions` endpoint (base URL, model and
optional key from `BROWSER_AGENT_*` settings; per the user's 2026-12-09 decision, local Ollama at
`http://localhost:11434/v1` is the target for real runs and needs no key), asks for JSON matching `decision_json_schema()`, and turns the reply into a
`Decision` with `parse_decision`. Test it with a mocked HTTP transport, then add `--model` to
`python -m browser_agent.demo` so the scenarios can run with it.
