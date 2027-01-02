# Project Status: browser-agent

Last updated: 2027-01-02 (session 31)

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
  cli.py            python -m browser_agent run "<goal>" --start-url URL [--expect-url REGEX]
                    [--expect-text TEXT] [--expect-answer TEXT] [--headed] (console.py: output
                    helpers shared with the demo, TerminalHelper for hand-offs)
  demo_server.py    serves demo_site/ on an ephemeral 127.0.0.1 port (background thread)
  browser/          BrowserSession lifecycle, NavigationResult, DialogEvent/PageErrorEvent
  observation/      observe.js (runs in page), PageObservation models (with per-page
                    document_id), observe_page()
  actions/          Action models (discriminated union on kind), ActionExecutor (target.js
                    pre-checks, navigation tracking), ActionResult, verify_action()
  decision/         Decision (act / finish / ask_human), DecisionContext, StepRecord,
                    DecisionModel protocol, parse_decision, prompt rendering,
                    openai_compat.py (OpenAI-compatible /chat/completions DecisionModel),
                    ScriptedDecisionModel + element_id (deterministic, not an LLM);
                    plan.py: Plan (steps, current, revision) and update_plan, the model's own notes
  agent/            BrowserAgent.run(goal, start_url): observe -> decide -> perform -> record,
                    step budget, consecutive-failure limit, repeated-step limit (repeats.py), CAPTCHA and login-wall hand-off
                    (human_handoff_reason); AgentRun with an optional GoalVerdict
  evaluation/       GoalCheck (url regex, page texts, answer texts, exact finish.data values),
                    verify_goal -> GoalVerdict (met / not_met / unverifiable, per criterion)
  tracing/          TraceWriter: per-run folder <UTC start>-<goal slug>, step-NNN.png after
                    every recorded step, final.png, run.json (RunTrace / TracedStep)
  scenarios.py      10 demo scenarios (goal, start page, GoalCheck, scripted solution), plus
                    STOP_SCENARIOS, two runs that must end in a stop (demo --stops)
  demo.py           python -m browser_agent.demo [--model scripted|openai_compat]: all
                    scenarios, traced, exit 0/1 (2 = model server not usable)
demo_site/          static laptop shop: catalog, 6 detail pages, search, delayed-results search,
                    two-step shipping form, stock list that redraws itself, shortlist with new tabs,
                    delivery times with a silent button, sign-in, orders page with a sign-in panel,
                    alert, CAPTCHA marker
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
- (ADR 0011) A visible password field ends the run with `needs_human` before the model is asked,
  like a CAPTCHA; checked on the start page and after every step, ahead of the limits.
- (ADR 0005) Traces are opt-in (`trace_dir`), pydantic dumps of the agent's own models, never end
  a run on a screenshot failure, and mask `fill` text aimed at masked or refused fields.

## Milestones

| # | Roadmap step | Status |
|---|---|---|
| 1 | Repository setup and architecture | Done |
| 2 | Browser lifecycle management | Done |
| 3 | Playwright integration | Done |
| 4 | Page observation | Done (main frame only) |
| 5 | Browser action abstraction | Done (click, fill, select, check/uncheck, scroll, submit, press, navigate, back, wait) |
| 6 | Goal and task planning | Done in code (per-step decisions; plans written with the first action, shown back each turn, revisable; OpenAI-compatible provider); not run with a live model |
| 7 | Action execution loop | Done (observe -> decide -> act -> record, step budget, failure limit; scripted model only) |
| 8 | State verification | Done for actions (change report) and goals (GoalCheck verdicts); no LLM judge for open-ended goals |
| 9 | DOM-based interaction | Done (data-agent-id targeting with live pre-checks) |
| 10 | Error recovery | Partial (failed steps fed back to the model, re-observe after raised errors, failure limit, rejected `finish` claims fed back and retried within `max_goal_retries`, bounded `wait` for late content with timeouts as data, repeated steps pointed out to the model and a run that goes in circles stopped, ADR 0017; no strategies) |
| 11 | Execution traces | Done (run.json + PNG per step via `trace_dir`, also for crashed and interrupted runs; `trace FOLDER` writes a self-contained HTML report, ADR 0016) |
| 12 | Goal completion evaluation | Done (GoalCheck / verify_goal wired into BrowserAgent.run and, as `--expect-*`, into the `run` command) |
| 13 | Reproducible demo scenarios | Done (10 scenarios with checks and scripted solutions, six with a recovery: rejected finish, late content, form validation error, changed layout, repeated dead button, dead link and dialog; one across new tabs; `python -m browser_agent.demo`; `--stops` runs the two scenarios that must end in a stop) |
| 14 | Documentation and deployment | Partial (README with a quick start, `docs/architecture.md`, `docs/features.md`, `CHANGELOG.md`, documentation tests, ADRs 0001-0017, CI on GitHub Actions, `constraints.txt` with the versions it installs; no Docker, no release) |
| - | Safety: login-wall stop | Done (loop-owned stop at a visible password field, ADR 0011; shown by `demo --stops`) |

Delivery schedule position (2026-12-17): Week 3 (Advanced capabilities, Dec 17–23). Week 3's items
(observation, planning, action execution) are done in code; on 2026-12-17 CI came first, then the
login-wall stop and the general `run` command (both committed 2026-12-18). Next: Docker (planned for
2026-12-19, postponed because Docker Desktop was not running and the open question, Chromium's
sandbox for a non-root user, needs a local image to answer).

Earlier: Week 2 (Core functionality, Dec 10–16). Ahead of plan (goal
verification was planned for Week 4). The OpenAI-compatible provider exists and drives a real
scenario over a mocked server; a live end-to-end run is blocked on a local model server (Ollama)
or a key.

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

- 2026-12-10: `OpenAICompatDecisionModel` (`decision/openai_compat.py`): SYSTEM_PROMPT +
  rendered context to `/chat/completions`, `response_format` json_schema / json_object / none,
  fence stripping, invalid answers as `InvalidDecisionError`, bounded backoff on 429/5xx/transport
  errors, typed provider errors in `errors.py`; `LLMSettings` (`BROWSER_AGENT_LLM_*`); demo
  `--model openai_compat` with a `/models` pre-check that exits 2 with a clear message; 43 unit
  tests over `httpx.MockTransport` and 2 headless-Chromium loop tests driven by a mock server;
  ADR 0006.

- 2026-12-11: goal-verdict recovery: a `not_met` verdict on a `finish` claim is recorded on the step
  (`StepRecord.goal_check`, failed step) and fed back in the next prompt (unmet criteria with what
  was observed, not the expected values), bounded by `max_goal_retries`
  (`BROWSER_AGENT_MAX_GOAL_RETRIES`, default 1, 0-10); `unverifiable` is never retried; rejected
  claims count toward the consecutive-failure limit; `AgentRun.rejected_finishes`; traces carry
  `goal_check`. New scenario `price-from-product-page` (sale price on the product page differs from
  the catalog list price) whose scripted solution is rejected once and recovers; demo prints
  rejected claims. 29 new tests (5 in real Chromium), ADR 0007.

- 2026-12-14: `wait` action (`WaitAction`: `timeout_ms`, optional `text`; the executor polls the
  visible page text every 100 ms and follows a navigation during the wait; `ActionResult.wait` is a
  `WaitOutcome`; a missed condition is a failed result of kind `wait_timed_out`; requests above
  `BROWSER_AGENT_MAX_WAIT_MS` (default 5000) are cut and flagged `capped`; refused with
  `captcha_blocked` when a CAPTCHA is observed before or appears during the wait). Demo pages
  `slow-search.html` (results rendered 1200 ms after load) and `shipping.html` (JS validation, then
  a confirmation step). Scenarios `wait-for-delayed-results` (early claim rejected, then wait, then
  finish from the page) and `fix-shipping-form-error` (reads the page's error line, fills the field
  it names, resubmits). Demo 6 of 6. 45 new tests (23 in real Chromium), ADR 0008.

- 2026-12-15: plans (`decision/plan.py`): optional `plan` and `plan_step` on `act` decisions, kept by
  the loop, rendered with the current step marked plus a reminder after a failed step, revised by
  sending new steps; `AgentRun.plan`, `RunTrace.plan` (older traces still load) and a demo output
  line. A wrong `plan_step` is ignored, never a failed step. `search-by-processor` and
  `fix-shipping-form-error` send plans, the latter revises its plan after the form error. 26 new
  tests (4 in real Chromium), ADR 0009.

- 2026-12-16: scenario `recover-from-changed-layout` and `demo_site/stock-list.html`: an id from
  before a redraw fails as `element_not_found`, nothing is clicked by mistake, the plan is revised
  and the new button is found. The redraw is caused by an action, not a timer, so the scenario does
  not depend on machine speed. The demo prints failed steps, and its output survives a console
  encoding that lacks a character. 9 new tests (all in real Chromium), ADR 0010.
- 2026-12-17: GitHub Actions CI (`ci.yml`: ruff, ruff format, mypy, pytest with headless Chromium
  on Ubuntu, Python 3.12 and 3.14) and `.gitattributes` `eol=lf`; README badge. Green on the first run.
- 2026-12-17: login-wall stop. `human_handoff_reason(observation)` in the loop: a CAPTCHA, then a
  visible password field (`signals.likely_login_wall`), ends the run with `needs_human` and
  "a login form (visible password field) is shown on <url>; a human must sign in" before the model
  is asked. Checked on the start page and after every step, before the step budget and failure
  limit (this also changes the CAPTCHA edge case where the last allowed step opened the CAPTCHA
  page: now `needs_human`, before `step_budget_exhausted`). Demo page `orders.html` (sign-in panel
  opened by a button) and test-only scenario `stop-at-login-wall` whose scripted model wants to
  fill and submit the form; the run stops after the click with the form empty. The trace-masking
  test of a refused sensitive fill now uses a one-time-code field (a password page never reaches
  the model). 14 new tests (3 in real Chromium), ADR 0011 (supersedes the login bullet of ADR 0003).

- 2026-12-18: `python -m browser_agent run "<goal>" --start-url URL [--trace-dir DIR] [--headed]
  [-v]` (`cli.py`, `__main__.py`): server check before the browser, exit codes 0 / 1 / 2, finished
  runs labelled as unverified claims, typed text left out of the step list, start URLs limited to
  http(s) without credentials. Provider errors during a run are logged without a traceback. 18 new
  tests, 5 of them running the command as a process with real Chromium, ADR 0012.

- 2026-12-19 (session 15): goal checks for `run`: `--expect-url REGEX`, `--expect-text TEXT` and
  `--expect-answer TEXT` (the last two repeatable) build a `GoalCheck`, so a failed claim goes back to
  the model within `BROWSER_AGENT_MAX_GOAL_RETRIES`. With a check, exit code 0 means it was met
  (`not_met` and `unverifiable` are 1) and the output lists every criterion. Unusable expectations are
  usage errors. 8 new tests, 2 of them running the command with real Chromium, ADR 0013.

- 2026-12-19 (session 16): a traced run that raises or is cancelled still writes `run.json`, with the
  trace-only statuses `crashed` / `interrupted`, the steps so far and what it was doing; the exception
  goes on to the caller. Trace `format_version` 2 (1 still loads). `run` exits 130 on Ctrl+C without a
  traceback. 9 new test cases, with a real SIGINT in two of them; ADR 0014.

- 2026-12-20 (session 17): tabs opened by a click, a form or a key press are followed, however slow
  their server is; `go_back` closes them again (`BrowserSession.follow_tab` / `close_tab`,
  `ActionResult.tab`). The login-wall and CAPTCHA stops apply in the new tab. 16 new tests with real
  Chromium, ADR 0015.
- 2026-12-20 (session 18): eighth demo scenario, `choose-after-comparing-tabs`, on the new page
  `demo_site/shortlist.html`: two spec sheets open in new tabs, `go_back` closes each, and the choice is
  made on the first page. The check needs text that page loses on a reload. 4 new test cases with real
  Chromium, one showing that coming back by address instead is not met.
- 2026-12-21 (session 19): start-page warning. `start_page_warning` in `evaluation/goal.py` reports when
  every page criterion of a goal check (URL pattern and page texts) already holds on the start page; the
  loop logs it, keeps it in `AgentRun.warnings` and the trace (`RunTrace.warnings`, optional, so older
  traces still load), and `run` ends its output with a `Warning:` line. Exit codes are unchanged. 10 new
  test cases; ADR 0013 consequence updated. None of the eight demo scenarios triggers it.
- 2026-12-21 (session 20): hand-off to a person. `BrowserAgent(..., human=HumanHelper)` asks a person
  at a CAPTCHA or login form (start page or after a step) instead of stopping; when they say it is
  done, the page is observed again and the same run goes on if no signal is left, else they are asked
  again, at most `MAX_HANDOFFS` (3) times per run. Each answer is a `HumanHandoff` (`resumed`,
  `still_blocked`, `stopped`) in `AgentRun.handoffs`, `RunTrace.handoffs` (optional, older traces
  load) and the `run` output. `run --headed` with a terminal on stdin uses `TerminalHelper` (Enter
  continues, `stop` or end of input ends; input on a daemon thread so Ctrl+C is immediate); headless,
  piped input and the demo stop as before. 17 new test cases (8 with real headless Chromium); ADR 0011
  addendum. Not tried by hand in a headed window: `run` needs a model server, and none runs here.
- 2026-12-22 (session 21): refused sensitive text masked in the run itself. `mask_step` (and `MASK`)
  moved from `tracing/writer.py` to `decision/models.py`, next to `StepRecord`, and the loop applies it
  in `record()` before it keeps a step, so `AgentRun.steps`, the trace and any caller see `********`
  for a fill into a masked or refused-as-sensitive field. The trace writer still applies it (masking
  twice changes nothing); `browser_agent.tracing` still exports both names. 1 new test case (the
  `run` command against a local page with a one-time-code field: the code is in neither stdout,
  stderr with `-v`, nor `run.json`), 1 extended (`AgentRun` and its JSON). ADR 0005, section 5
  amended.

- 2026-12-22 (session 22): the model is told about a hand-off. `DecisionContext.handoffs` carries them
  and the prompt puts one line per completed hand-off between the steps where it happened: a person took
  over, continue from the current page, do not repeat that part or claim it. The earlier plan was to show
  it once; it stays in later prompts instead, because each decision is a new request without memory.
  `HumanHandoff` moved to `decision/models.py` (still exported by `browser_agent.agent`). 4 new test
  cases and one real headless hand-off test extended; ADR 0011 addendum.

## Remaining tasks

- A live run of the scenarios with a real model (Ollama not installed here, no API key).
- Docker setup.

- 2026-12-23 (session 23): trace report. `python -m browser_agent trace FOLDER` writes one
  `report.html` next to `run.json` (`tracing/report.py`: `render_report`, `write_report`): goal, plan,
  steps with decision, result, dialogs, changes and embedded screenshot, hand-offs in their place,
  warnings, goal checks. All text is escaped, no links, no script, a content security policy that blocks
  requests, and only files directly in the folder are embedded. 14 new unit test cases and one that
  loads a real run's report in Chromium. All 43 traces on this PC (since 2026-12-10) render. ADR 0016.

- 2026-12-28 (session 24): runs that go in circles. `agent/repeats.py` marks a step that does the same
  action on the same visible page state as an earlier one (`StepRecord.repeat_of`), which covers a button
  without effect and a walk between two pages. The prompt says so and asks for something else; after
  `BROWSER_AGENT_MAX_REPEATED_STEPS` in a row (default 3, 0 = never) the run ends as `going_in_circles`.
  Waits, scrolls that moved and failed steps do not count; a hand-off to a person clears the memory. Trace
  format 3 (1 and 2 still load), shown in the trace report. 19 new test cases, 5 in Chromium. ADR 0017.

- 2026-12-28 (session 25): ninth demo scenario, `stop-repeating-a-dead-button`, on the new page
  `demo_site/delivery.html`: a button that silently needs a region first. The scripted solution clicks it
  twice and chooses the region only if the loop marked the second click as a repeat. The demo prints
  repeated steps. A test on the same page covers the run that keeps clicking and ends as
  `going_in_circles`. 4 new test cases in Chromium; ADR 0017 addendum.

- 2026-12-29 (session 26): `python -m browser_agent.demo --stops` runs the scenarios whose right outcome is
  a stop: `stop-at-login-wall` (`needs_human`) and the new `stop-going-in-circles` (`going_in_circles`).
  `Scenario.expected_status` and `ended_as_expected` compare each run with the stop it must end in; the
  count is separate, so "N of N goal checks met" is unchanged. Scripted decisions only. 6 new test cases,
  5 of them in Chromium; addenda to ADRs 0011 and 0017.

- 2026-12-29 (session 27): the change report names an HTTP error page (status 400 or more) and quotes the text
  of a dialog. Both were in the result and the trace, but the model never saw them. Tenth demo scenario,
  `get-past-a-dead-link-and-a-dialog`, on the new page `demo_site/warranty.html`: a link to a missing page,
  then a form whose `alert` holds the code to enter. The demo prints both. 11 new test cases, 3 of them in
  Chromium; ADR 0002 addendum.

- 2026-12-30 (session 28): the start page is reported like an action. An HTTP error, dialogs and page errors met
  while it opens are in `AgentRun.start_notes`, in every prompt before the first step, in `run.json` (optional
  field, format 3) and in the trace report; an HTTP error is also a run warning, so `run` prints it. A crashed
  or interrupted run's trace now keeps its warnings. 6 new test cases, 5 of them in Chromium; ADR 0002 addendum.

- 2026-12-30 (session 29): release preparation, no tag. The README starts with what the agent does, what is not
  proven and a quick start; the long feature list moved to `docs/features.md`. `CHANGELOG.md` (what works, unverified,
  known limits). New tests: `.env.example` and the README's model server table against the settings, links and
  sections of three documents, the version, the three complete README examples run in Chromium, and both demo output
  blocks compared with a real run (ports and trace folders aside; they matched as they were). 10 new test cases.

- 2027-01-01 (session 30): `docs/architecture.md`: the loop as a diagram with every way a run ends, a table of those
  statuses, and the modules with what they use. `tests/unit/test_architecture.py` (4 test cases) compares the diagram and
  the table with `RunStatus`, the module table with the imports, checks that only `agent`'s use of `tracing` would close a
  cycle, and that only `browser`, `observation` and `actions` (and one type in `config`) use Playwright. Linked from the
  README. No change in `src`.

- 2027-01-02 (session 31): `constraints.txt` with the exact version of every installed package, direct or not. CI and
  the README install with it, and CI fails if a package is installed that the file does not pin. The versions are
  those of the green CI runs of 2027-01-01 (the same on Python 3.12 and 3.14), then checked on Windows in a new
  environment. `tests/unit/test_constraints.py` (3 test cases): every direct dependency has a pin within its range,
  and no documented install leaves the file out. No change in `src`. Playwright
  1.66.1 needs its own Chromium: run `playwright install chromium` again after updating.

## Definition of done, checked on 2026-12-30, updated 2027-01-02

| # | Point | State |
|---|---|---|
| 1 | Working end-to-end implementation | Met with scripted decisions and a scripted HTTP server in real Chromium; **open** for a real model |
| 2 | Documented architecture | Met (`docs/architecture.md`, checked against the code by a test, `docs/features.md`, ADRs 0001-0017) |
| 3 | Reproducible setup | Partly: README, pinned versions (`constraints.txt`); **open**: no Docker image |
| 4 | Automated tests of critical functions | Met (see Test status) |
| 5 | Error handling and logging | Met (typed errors, failures as data, text logs, traces of crashed runs); no JSON logs |
| 6 | Runnable demonstration | Met (10 goals and 2 stops, output compared with the README) |
| 7 | Limits and trade-offs documented | Met (`CHANGELOG.md`, this file, ADRs) |
| 8 | Complete README with examples | Met; the complete Python examples are run by a test |
| 9 | No placeholders for advertised functions | Met (no TODO, stub or fake provider in `src`) |
| 10 | Stable versioned release | **Open**: version 0.1.0, no tag (needs the owner's sign-off); no LICENSE file (the owner's choice) |

## Known bugs and limitations

- Start notes cover the page as it opened; a dialog that a timer opens before the first action, but after the
  first observation, is reported nowhere but in `session.events`. Page errors there can be noise for the model.
- A `confirm` is always dismissed, so a goal that needs one accepted cannot be reached.

- Circles: a page whose text changes on every load never counts as the same, content past the observation
  limits is not compared, and polling by reloading an unchanged page is stopped after three repeats. How a
  real model reacts to the message is unmeasured.
- The trace report shows whatever the trace holds: unmasked plan, reason and ordinary typed text, and the
  screenshots. One report is one run; there is no list or comparison.

- Plans are the model's notes: progress is what it claims, nothing compares actions with the plan,
  and only a failed step (not a successful one with a bad effect) triggers the reminder to revise.
  Whether plans help a real model is unmeasured. Plan and reason text are traced unmasked.
- `recover-from-changed-layout` scripts both the mistake and the recovery; whether a real model
  recovers from `element_not_found` is unmeasured. A page that keeps its nodes and only changes
  their text is not covered by any scenario.

- `wait` sees only the main frame's visible text; the mid-wait CAPTCHA check looks for CAPTCHA
  elements only (script- or iframe-only challenges are caught by the observations before and
  after); polling adds up to 100 ms. How a real model uses `wait` is unmeasured.
- `wait-for-delayed-results` spends the run's single goal retry on the scripted early claim, so it
  is not met with `BROWSER_AGENT_MAX_GOAL_RETRIES=0`. Its "read too early" step assumes the first
  observation happens within 1.2 s of page load; a longer stall would make the early claim correct
  (goal still met, recovery-shape assertions would fail). Flakiness runs were sequential on an idle
  machine, not under CPU load.

- Goal-verdict recovery is shown only with the scripted model; how a real LLM uses the rejection
  feedback is unverified. The demo prints a stderr warning for the rejected step (the loop's
  failed-step log).

- The text of a refused sensitive `fill` is masked in `AgentRun.steps` and the trace, but the model's
  own reply held it and went through the provider; a server or proxy that logs requests keeps it. A
  killed process, or Ctrl+C during the final screenshot, leaves no `run.json`.
  Traced `duration_ms` includes screenshot time.

- Hand-offs: only page signals (CAPTCHA, visible password field) are handed to a person; `ask_human`
  and a refused sensitive input still end the run. Whether a real model follows the line that says a person took over is
  unmeasured.
  Waiting for the person has no time limit. The `run --headed` prompt has been tested with scripted
  input only, never in a real headed session.

- Observation covers the main frame only; iframes are checked only for CAPTCHA markers;
  shadow DOM is not traversed.
- Accessible names are approximated, not the full accessible-name algorithm.
- Launch-failure cleanup in `BrowserSession.start()` is not covered by a test.
- Only headless mode has been exercised.
- Demo sign-in is intentionally not implemented (the page says so).
- New tabs (ADR 0015): the model cannot choose between tabs; if an action opens several, the last one is
  followed; unused tabs stay open until the session ends; downloads are ignored.
- Navigations and tabs started later than one
  animation frame after an action (e.g. timers) are not waited for.
- Elements hidden with `opacity: 0` (custom-styled checkboxes) count as not visible.
- `select` picks a single option; some Playwright error mappings rely on message text.
- Verification lists hidden elements as "removed" unless `include_hidden` is used.
- The loop observes with default limits (visible elements only, capped text); `include_hidden`
  and observation limits are not configurable per run yet.
- `AgentRun.status == "finished"` means "reported by the model"; only `goal_met` (with a check)
  means verified. Goal checks are literal: substrings can over-match ("1 result" is inside
  "11 results") and free-form answers are not judged.
- The OpenAI-compatible provider has never talked to a live server; whether Ollama/vLLM accept the
  decision schema in `json_schema` mode, and how a local model does on the scenarios, is unknown.
  In `json_schema` mode the schema is not repeated in the prompt.
- The demo's `/models` pre-check rejects a model the server does not list; there is no skip flag.
- `run` without an `--expect-*` option still exits 0 when "the model said it is done". An expectation
  that already holds on the start page proves nothing; the command now warns about it but still exits 0
  when the check is met. The warning looks only at the start page: a page criterion that becomes true
  on an unrelated page is not detected. Without `--headed` at a terminal, `needs_human` ends the run.
- The login-wall stop is a visible password field in the main frame, nothing more. It also stops
  at sign-up and change-password forms and at header sign-in boxes (on a site with one on every
  page, every run stops on its first page; there is no opt-out). It misses username-first steps
  before the password page (the model may type a username or e-mail there), "Sign in with ..."
  buttons and magic-link pages, password fields in iframes or shadow roots, `opacity: 0` inputs
  and HTTP authentication dialogs; there only the model's `ask_human` and the executor's refusal
  of password-like fields remain. The scenario is scripted; no real model has met the stop.

- CI installs `constraints.txt` only, so a new release of a dependency that breaks something is noticed when the
  file is refreshed, not before. The build backend (hatchling) is not pinned, and the pins carry no hashes.

## Test status

2027-01-02 (session 31): `pytest` 512 passed, run as parallel
parts; ruff, ruff format, mypy (35 source files) clean, all on the versions in `constraints.txt`. No live model run.

2027-01-01 (session 30): `pytest` 509 passed, run as five parallel parts; ruff, ruff format, mypy (35 source
files) clean. No live model run.

2026-12-30 (session 29): `pytest` 504 passed, run as eight parallel parts; ruff, ruff format, mypy (35 source
files) clean. No live model run.

2026-12-30 (session 28): `pytest` 494 passed, run as eight parallel parts; ruff, ruff format, mypy (35 source
files) clean. No live model run.

2026-12-29 (session 27): `pytest` 488 passed (real headless Chromium included, run in parallel parts),
`ruff check`, `ruff format --check`, `mypy src` (strict, 35 source files) clean; `python -m
browser_agent.demo` meets 10 of 10 goal checks and `--stops` 2 of 2 expected stops. No live model run.

2026-12-29 (session 26): `pytest` 477 passed (real headless Chromium included, run in parallel parts),
`ruff check`, `ruff format --check`, `mypy src` (strict, 35 source files) clean; `python -m
browser_agent.demo` meets 9 of 9 goal checks and `--stops` 2 of 2 expected stops. No live model run.

2026-12-28 (session 25): `pytest` 471 passed (real headless Chromium included, run in parallel parts),
`ruff check`, `ruff format --check`, `mypy src` (strict, 35 source files) clean; `python -m
browser_agent.demo` meets 9 of 9 goal checks. No live model run.

2026-12-28 (session 24): `pytest` 467 passed (real headless Chromium included, run as four parallel
parts), `ruff check`, `ruff format --check`, `mypy src` (strict, 35 source files) clean; `python -m
browser_agent.demo` meets 8 of 8 goal checks. No live model run.

2026-12-23 (session 23): `pytest` 448 passed (real headless Chromium included, run as four parallel
parts), `ruff check`, `ruff format --check`, `mypy src` (strict, 34 source files) clean; `python -m
browser_agent.demo` meets 8 of 8 goal checks. No live model run.

2026-12-22 (session 22): `pytest` 433 passed (real headless Chromium included, run as four parallel
parts), `ruff check`, `ruff format --check`, `mypy src` (strict, 33 source files) clean; `python -m
browser_agent.demo` meets 8 of 8 goal checks. No live model run.

2026-12-22 (session 21): `pytest` 429 passed (real headless Chromium included), `ruff check`,
`ruff format --check`, `mypy src` (strict, 33 source files) clean; `python -m browser_agent.demo`
meets 8 of 8 goal checks. No live model run.

2026-12-21 (session 20): `pytest` 428 passed (real headless Chromium included), `ruff check`,
`ruff format --check`, `mypy src` (strict, 33 source files) clean; `python -m browser_agent.demo`
meets 8 of 8 goal checks. No live model run.

2026-12-21 (session 19): `pytest` 411 passed (real headless Chromium included), `ruff check`,
`ruff format --check`, `mypy src` (strict, 33 source files) clean; `python -m browser_agent.demo`
meets 8 of 8 goal checks, with no start-page warning. No live model run.

2026-12-20 (session 18): `pytest` 401 passed (real headless Chromium included), `ruff check`,
`ruff format --check`, `mypy src` (strict, 33 source files) clean; `python -m browser_agent.demo`
meets 8 of 8 goal checks. No live model run.

2026-12-20 (session 17): `pytest` 397 passed (real headless Chromium included; the 16 tab tests also
passed 5 times on their own), `ruff check`, `ruff format --check`, `mypy src` (strict, 33 source files)
clean; `python -m browser_agent.demo` meets 7 of 7 goal checks. No live model run.

2026-12-19 (session 16): `pytest` 381 passed (real headless Chromium included), `ruff check`,
`ruff format --check`, `mypy src` (strict, 33 source files) clean; `python -m browser_agent.demo`
meets 7 of 7 goal checks. No live model run.

2026-12-19 (session 15): `pytest` 372 passed (real headless Chromium included), `ruff check`,
`ruff format --check`, `mypy src` (strict, 33 source files) clean; `python -m browser_agent.demo`
meets 7 of 7 goal checks. `run` with a goal check was driven by a localhost server with prepared
replies, not by a language model.

2026-12-18 (session 14): `pytest` 364 passed (real headless Chromium included), `ruff check`,
`ruff format --check`, `mypy src` (strict, 33 source files) clean; `python -m browser_agent.demo`
meets 7 of 7 goal checks. The `run` command was driven by a localhost server with prepared replies,
not by a language model.


2026-12-18 (session 13): the login-wall stop (written in the 2026-12-17 evening session, which ended
before committing; reviewed, re-checked and committed on 2026-12-18) with README line wrapping
fixed. `pytest` 346 passed (real headless Chromium included), `ruff check`, `ruff format --check`,
`mypy src` (30 source files) clean.

2026-12-17 (session 12): `pytest` 346 passed (106 real headless Chromium tests); the five
login-wall and sensitive-fill browser tests passed 3 more runs in a row; `ruff check`,
`ruff format --check`, `mypy src` (strict, 30 source files) clean; `python -m browser_agent.demo`
exits 0 with 7 of 7 goal checks met (the login-wall scenario is not part of the demo). No live
model run.

2026-12-17: first GitHub Actions run (Ubuntu, Python 3.12 and 3.14, Chromium installed with
`playwright install --with-deps`) passed: ruff, ruff format, mypy and all tests, browser tests
included. Locally on the same tree: `pytest` 332 passed, ruff, ruff format and mypy clean.

2026-12-16: `pytest` 332 passed (103 real headless Chromium tests; the changed-layout and scenario
tests passed 3 more runs in a row); `ruff check`, `ruff format --check`, `mypy src` (strict, 30
source files) clean; `python -m browser_agent.demo` exits 0 with 7 of 7 goal checks met. No live
model run (no model server or key on this PC).

2026-12-15: `pytest` 323 passed (94 real headless Chromium tests; the plan and scenario tests passed
3 more runs in a row); `ruff check`, `ruff format --check`, `mypy src` (strict, 30 source files)
clean; `python -m browser_agent.demo` exits 0 with 6 of 6 goal checks met. No live model run (no
model server or key on this PC).

2026-12-14: `pytest` 297 passed (90 real headless Chromium tests; the wait, scenario and trace
tests passed 6 runs in a row); `ruff check`, `ruff format --check`, `mypy src` (strict, 29 source
files) clean; `python -m browser_agent.demo` exits 0 with 6 of 6 goal checks met. No live model run
(no model server or key on this PC).

2026-12-11: `pytest` 252 passed (67 real headless Chromium tests; the new scenario and trace tests
passed 5 runs in a row); `ruff check`, `ruff format --check`, `mypy src` (strict, 29 source files)
clean; `python -m browser_agent.demo` exits 0 with 4 of 4 goal checks met.

2026-12-10: `pytest` 223 passed (62 real headless Chromium tests, 2 of them driving a scenario
through the OpenAI-compatible provider over a mock server); `ruff check`, `ruff format --check`,
`mypy src` (strict, 29 source files) clean; `python -m browser_agent.demo` exits 0 with 3 of 3
goal checks met; `--model openai_compat` without a server exits 2 with a clear message.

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
- ADR 0015: one current page that follows the tab an action opens, instead of a tab list for the model;
  a tab on its way is recognised by its navigation request, not by waiting a fixed time.
- ADR 0013: `run` expectations map to `GoalCheck`; only a met check exits 0; the model is never told
  the expected values.
- ADR 0011: the loop stops at a visible password field like at a CAPTCHA, before the model is
  asked, with the existing `needs_human` status; the simple signal's false positives and negatives
  are written down; the login-wall scenario stays out of `SCENARIOS` so the demo keeps "N of N met".
- ADR 0010: the changed-layout scenario redraws the page through an action instead of a timer, and
  its check rules out a click on another laptop's button.
- ADR 0009: the plan travels on the `act` decision (no separate planning call), is a note and never a
  program, and a bookkeeping mistake in it never costs an action; `format_version` stays 1.
- ADR 0008: `wait` takes an expected text rather than an element id and reports whether it appeared;
  a missed condition is data, not an exception or a hand-off; long requests are capped, not
  rejected; a wait is refused on a CAPTCHA page so it cannot be used to sit one out.
- ADR 0007: only `not_met` is retried (never `unverifiable`); the rejection lists unmet criteria and
  observations but not expected values; rejected claims are ordinary failed steps for the
  consecutive-failure limit.
- ADR 0006: one OpenAI-compatible HTTP provider (local Ollama as the real-run target), text-only
  context, configurable `response_format` without automatic fallback, invalid answers reuse
  `InvalidDecisionError`, transport failures are typed provider errors ending the run.

## Recommended next tasks

1. Docker image for the demo and the `run` command (Docker Desktop runs on this PC when the user has
   it open).
2. A live run of the ten scenarios and of `run` with Ollama once it is installed with a model
   pulled (user action), with and without plans.
3. An opt-out or a narrower rule for the login-wall stop on sites with a sign-in box on every page,
   once a real run shows how often it gets in the way.

## Exact next step

(Carried over: Docker Desktop was not running on 2027-01-02 either. The previous fallback, pinned versions in
`constraints.txt`, is done. Without Docker no gap is left that needs neither a model nor the owner, so a session
without a commit is the right outcome then. The image should install with `-c constraints.txt`.)

Add a `Dockerfile` on Python 3.12 slim: `pip install .`, `playwright install --with-deps chromium`
(headless shell only if that is enough for the demo), a non-root user, `demo_site/` copied in and
the default command `python -m browser_agent.demo --trace-dir /tmp/traces`. Check whether Chromium's
sandbox works for that user without extra container privileges; if it does not, document the
trade-off in an ADR rather than silently passing `--no-sandbox`. Add `.dockerignore` and a CI job
that builds the image and requires "10 of 10 scenario goal checks met", following
agent-orchestrator's `Dockerfile` and CI job.
