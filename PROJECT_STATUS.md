# Project Status: browser-agent

Last updated: 2026-12-04 (session 2)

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

## Milestones

| # | Roadmap step | Status |
|---|---|---|
| 1 | Repository setup and architecture | Done |
| 2 | Browser lifecycle management | Done |
| 3 | Playwright integration | Done |
| 4 | Page observation | Done (main frame only) |
| 5 | Browser action abstraction | Done (click, fill, select, check/uncheck, scroll, submit, press, navigate, back) |
| 6 | Goal and task planning | Not started |
| 7 | Action execution loop | Not started |
| 8 | State verification | Partial (factual per-action change report; no goal-level judgement) |
| 9 | DOM-based interaction | Done (data-agent-id targeting with live pre-checks) |
| 10 | Error recovery | Not started |
| 11 | Execution traces | Partial (dialog and page-error events only) |
| 12 | Goal completion evaluation | Not started |
| 13 | Reproducible demo scenarios | Partial (demo site exists, no scenarios yet) |
| 14 | Documentation and deployment | Partial (README, ADRs 0001-0002; no Docker) |

Delivery schedule position: Week 1 (Foundations, Dec 3–9). On track.

## Completed tasks

- 2026-12-03: project tooling (hatchling, ruff, mypy strict, pytest + pytest-asyncio), config,
  error hierarchy, BrowserSession, navigation results, dialog and page-error capture,
  screenshots, page observation with login-wall and CAPTCHA signals, local demo site and server.
- 2026-12-04: action layer: typed action models with `parse_action()` for model tool calls,
  `ActionExecutor` with live target pre-checks, stale-observation detection, navigation
  tracking for submits/Enter, sensitive-input and CAPTCHA refusals (human hand-off), typed
  errors, `ActionResult`, post-action `verify_action()` change report, ADR 0002.

## Remaining tasks

- Pluggable LLM provider abstraction and a deterministic scripted provider for tests/demos.
- Goal planning, agent loop, retry/recovery, human hand-off on login/CAPTCHA.
- Action history and execution traces, goal completion evaluation, structured final results.
- Demo scenarios (task collection), more demo pages (changed layouts, slow pages, multi-step forms).
- Docker setup.

## Known bugs and limitations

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

## Test status

2026-12-04: `pytest` 90 passed (36 real headless Chromium tests, 17 of them action tests,
which were also run 6 times in a row without failures); `ruff check`, `ruff format --check`,
`mypy src` (strict, 15 source files) clean.

2026-12-03: `pytest` 48 passed (19 real headless Chromium tests, marker `browser`);
`ruff check`, `ruff format --check`, `mypy src` (strict) all clean.
Playwright 1.65.3, Chromium build 1255, Python 3.14 on Windows 11.

## Important architectural decisions

- ADR 0001: data-agent-id stamping over raw selectors; local demo site over live websites;
  detection-only stance on CAPTCHA/login (hand off to a human, never bypass).

## Recommended next tasks

1. LLM provider protocol + deterministic scripted provider.
2. Planner and agent loop (observe -> decide -> act -> verify) with a step budget.
3. Recovery policy and human hand-off on login/CAPTCHA outcomes.

## Exact next step

Add `browser_agent/llm/`: an async `DecisionModel` protocol returning a validated next step
(`Action` via `parse_action`, or `finish(result)` / `ask_human(reason)`), a deterministic
`ScriptedDecisionModel` for tests and demos, and a compact observation-to-prompt serializer;
then `browser_agent/agent/loop.py` running observe -> decide -> perform -> record with a step
budget, tested end to end on the demo search scenario.
