# Project Status: browser-agent

Last updated: 2026-12-03 (session 1)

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
  observation/      observe.js (runs in page), PageObservation models, observe_page()
demo_site/          static laptop shop: catalog, 6 detail pages, search, sign-in, alert, CAPTCHA marker
```

Key design (see `docs/adr/0001-architecture-and-observation-model.md`):
- Elements are targeted by an agent-stamped `data-agent-id` (`e1`, `e2`, …), stable across
  observations of the same page and never reused, so stale ids fail instead of mis-targeting.
- HTTP 4xx/5xx are data on `NavigationResult`; timeouts and network failures are typed exceptions.
- Dialogs are dismissed (beforeunload accepted) and recorded so they never hang the agent.
- Sensitive input values (password, one-time code, card fields) are masked inside the page.

## Milestones

| # | Roadmap step | Status |
|---|---|---|
| 1 | Repository setup and architecture | Done |
| 2 | Browser lifecycle management | Done |
| 3 | Playwright integration | Done |
| 4 | Page observation | Done (main frame only) |
| 5 | Browser action abstraction | Not started |
| 6 | Goal and task planning | Not started |
| 7 | Action execution loop | Not started |
| 8 | State verification | Not started |
| 9 | DOM-based interaction | Not started |
| 10 | Error recovery | Not started |
| 11 | Execution traces | Partial (dialog and page-error events only) |
| 12 | Goal completion evaluation | Not started |
| 13 | Reproducible demo scenarios | Partial (demo site exists, no scenarios yet) |
| 14 | Documentation and deployment | Partial (README, ADR 0001; no Docker) |

Delivery schedule position: Week 1 (Foundations, Dec 3–9). On track.

## Completed tasks

- 2026-12-03: project tooling (hatchling, ruff, mypy strict, pytest + pytest-asyncio), config,
  error hierarchy, BrowserSession, navigation results, dialog and page-error capture,
  screenshots, page observation with login-wall and CAPTCHA signals, local demo site and server.

## Remaining tasks

- Action layer (click, fill, select, check, scroll, submit) with typed results and errors.
- Post-action state verification.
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

## Test status

2026-12-03: `pytest` 48 passed (19 real headless Chromium tests, marker `browser`);
`ruff check`, `ruff format --check`, `mypy src` (strict) all clean.
Playwright 1.65.3, Chromium build 1255, Python 3.14 on Windows 11.

## Important architectural decisions

- ADR 0001: data-agent-id stamping over raw selectors; local demo site over live websites;
  detection-only stance on CAPTCHA/login (hand off to a human, never bypass).

## Recommended next tasks

1. Action layer targeting data-agent-id, with typed `ActionResult` and errors.
2. Post-action verification by re-observing (URL/value/text changed, new dialogs/errors).
3. LLM provider protocol + deterministic scripted provider.

## Exact next step

Implement `browser_agent/actions/`: click, fill, select, check, scroll and submit actions that
resolve a `data-agent-id` from the latest observation, map missing/stale/disabled elements and
timeouts to typed errors, return an `ActionResult`, and verify the outcome by observing again.
Test against the demo search form, compare checkboxes (duplicate names on purpose) and
add-to-cart buttons.
