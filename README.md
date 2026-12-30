# browser-agent

[![CI](https://github.com/erahy/browser-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/erahy/browser-agent/actions/workflows/ci.yml)

An autonomous browser agent built on Playwright (Python). The goal is to take a natural-language
task, plan it, and drive a real browser through observe → act → verify → recover until the task
is done, pausing for a human at logins, CAPTCHAs and other access controls.

The browser layer, page observation, the action layer and the observe → decide → act loop
exist. Decisions come from a deterministic scripted model (tests and the default demo) or from
an OpenAI-compatible chat-completions server such as a local Ollama (see
[Using a real model](#using-a-real-model); not yet run against a live server). A finished run can be verified against a goal check written in advance, and
ten reproducible demo scenarios use it. A `finish` claim that fails the check can be sent back to
the model (bounded by `BROWSER_AGENT_MAX_GOAL_RETRIES`) so it keeps working. Runs can be traced to
disk (`run.json` plus a screenshot per step), and `python -m browser_agent.demo` runs every
scenario with tracing. `python -m browser_agent run` works on any goal and start page with a
configured model server, and verifies the result when given `--expect-*` options. The model can
write a short plan, see it again each turn and revise it. A bounded `wait` action covers content that
appears after a delay. Recovery strategies beyond "tell the model what failed" are not built.

## What exists today

- **Configuration** (`browser_agent.config.BrowserSettings`): headless mode, viewport, navigation
  and action timeouts, the longest allowed wait (`max_wait_ms`), artifacts directory, run limits
  (`max_steps`, `max_consecutive_failures`, `max_repeated_steps`, `max_goal_retries`). Read from `BROWSER_AGENT_*` environment variables or
  a `.env` file, validated by pydantic-settings. See `.env.example`. Model server settings are
  `browser_agent.config.LLMSettings` (`BROWSER_AGENT_LLM_*`).
- **Browser session** (`browser_agent.browser.BrowserSession`): async context manager that
  launches Chromium with one context and page, applies the viewport and default timeouts, and
  always closes, even when the body raises. `session.page` is the current tab.
  - `navigate(url)` returns a `NavigationResult` (final URL, HTTP status, timing). HTTP error
    statuses are reported in the result; timeouts raise `NavigationTimeoutError`, network
    failures raise `NavigationFailedError` with the Chromium `net::ERR_*` code.
  - `screenshot(name)` writes a PNG to `<artifacts_dir>/<session_id>/screenshots/`.
  - Unexpected `alert`/`confirm`/`prompt` dialogs are dismissed (`beforeunload` is accepted) and
    recorded in `session.events` with uncaught page errors, so dialogs never hang the agent.
- **Page observation** (`browser_agent.observation.observe_page`): returns a `PageObservation`
  with URL, title, a bounded text excerpt, and the interactive elements of the main frame in
  document order. Each element gets a stable `data-agent-id` (`e1`, `e2`, ...) stamped into the
  DOM, plus tag, role, accessible name, label, placeholder, input type, href, current value
  (password and similar fields masked), checked, visible, in-viewport and enabled. Page signals
  flag a likely login wall (visible password field) and a likely CAPTCHA (detection only). Each
  observation carries a random `document_id`, which changes on every navigation or reload.
- **Actions** (`browser_agent.actions`): typed pydantic actions, discriminated on `kind`:
  `click`, `fill`, `select` (by value or label), `check`, `uncheck`, `scroll` (page or element),
  `submit`, `press`, `navigate`, `go_back` and `wait`. `parse_action(dict)` validates model
  output.
  - `ActionExecutor(session).execute(action, observation)` resolves `[data-agent-id="eN"]` in
    the live page, checks the element first, acts with the configured action timeout and
    returns an `ActionResult`: success or a typed failure, URL before/after, whether the main
    frame navigated, the HTTP status of a loaded document, dialogs and page errors raised
    during the action, scroll offsets, duration.
  - Failures the agent can react to are data (`result.error.kind`): `stale_observation` (the
    page shows a newer document than the observation), `element_not_found`,
    `element_not_visible`, `element_disabled`, `element_not_editable`, `unsupported_element`,
    `option_not_found`, `invalid_action`, `wait_timed_out`, and two human hand-offs:
    `sensitive_input_blocked` and `captcha_blocked`. `result.raise_for_error()` raises the matching typed error.
    Timeouts (`ActionTimeoutError`) and navigations that produce no document
    (`ActionNavigationError`) raise.
  - When a click, a submitted form or a key press opens a new tab, the session moves to it and waits
    for it to load (`result.tab == "opened"`); `go_back` at the start of its history closes it and
    returns to the page it was opened from. Tabs a page opens on its own are ignored. See
    [ADR 0015](docs/adr/0015-new-tabs.md).
  - The executor never types into password, one-time-code or card fields unless it was built
    with `allow_sensitive_input=True`, and never acts on a CAPTCHA element or a form that
    contains one.
  - `executor.perform(action, observation)` also observes the page again and returns an
    `ActionOutcome` with an `ActionVerification`: URL/title/text changed, new document,
    elements added/removed, values, checked and enabled states that changed, whether the
    target now holds the filled text, selected option or checked state, scroll movement, new
    dialogs. An HTTP error page is named as one, and the text of a dialog is quoted (up to 300
    characters), because the page does not show it. It states facts; judging the goal is a later step.
    The same lines about the start page, which no action opened, are in `AgentRun.start_notes` and in
    every prompt; an HTTP error there is also a warning of the run.
  - `wait` is for content that a page renders after a delay:
    `{"kind": "wait", "text": "results", "timeout_ms": 3000}` returns as soon as the visible page
    text contains `text` (case and whitespace ignored), and is a failed result of kind
    `wait_timed_out` (data, not an exception) if it has not appeared in time. Without `text` it
    waits the whole `timeout_ms` (default 2000). `result.wait` says how it ended: the limit that
    applied, whether it was cut, the time waited and `condition_met`. One wait never takes longer
    than `BROWSER_AGENT_MAX_WAIT_MS` (default 5000, at most 60000); a longer request is cut to it.
    A wait is refused with `captcha_blocked` when the page shows a CAPTCHA, before or during the
    wait, so it cannot be used to sit out a challenge; it touches no element and types nothing.
    See [docs/adr/0008-wait-action-and-recovery-scenarios.md](docs/adr/0008-wait-action-and-recovery-scenarios.md).
- **Decisions** (`browser_agent.decision`): the `DecisionModel` protocol
  (`decide(context) -> Decision`) that a real LLM provider will implement. A decision is one of
  `act` (one typed action plus a reason), `finish` (answer and structured data) or `ask_human`
  (reason). Raw model output is validated with `parse_decision`; an invalid answer raises
  `InvalidDecisionError` and is never executed. `render_context` turns the goal, the recent
  steps and the current page into a compact prompt (one line per element, masked values never
  shown), and `decision_json_schema()` gives the schema for structured-output modes.
  `ScriptedDecisionModel` replays a fixed script; it is not a language model. Script steps can be
  functions of the context, so they can look elements up by name (`element_id(ctx,
  name="Keywords")`) the way a model reads ids from the observation.
  `OpenAICompatDecisionModel` sends the same prompt to an OpenAI-compatible
  `/chat/completions` endpoint (see [Using a real model](#using-a-real-model)).
- **Plans** (`browser_agent.decision.plan`): an `act` decision can carry `plan` (up to 10 short
  steps) and `plan_step` (the one it works on). The loop keeps the plan, shows it in every later
  prompt with the current step marked, and after a failed step reminds the model that it can send
  a new one. The plan is the model's own note: the loop never executes it, and a wrong `plan_step`
  is ignored rather than blocking the action. `run.plan` and `run.json` hold the final version;
  earlier ones are in the steps that set them. See
  [docs/adr/0009-model-written-plans.md](docs/adr/0009-model-written-plans.md).
- **Agent loop** (`browser_agent.agent.BrowserAgent`): `run(goal, start_url=...)` observes the
  page, asks the model for a decision, performs it through `ActionExecutor.perform`, feeds the
  new observation and the step history back, and repeats. Every step is recorded as a
  `StepRecord` (decision, action result, what changed, error). The run returns an `AgentRun`
  with a status: `finished`, `needs_human` (CAPTCHA or login form on the page, a refused
  sensitive input, or the model asked), `step_budget_exhausted` (`BROWSER_AGENT_MAX_STEPS`),
  `too_many_failures` (`BROWSER_AGENT_MAX_CONSECUTIVE_FAILURES` failed steps in a row),
  `going_in_circles` (below), `model_error` or `browser_error`. Invalid answers, refused actions, action timeouts and navigation errors are
  recorded and shown to the model on the next step instead of ending the run.
- **Runs in circles**: a step that does the same action on the same visible page state as an earlier
  one is marked (`StepRecord.repeat_of`) and the model is told to try something else. After
  `BROWSER_AGENT_MAX_REPEATED_STEPS` such steps in a row (default 3, 0 turns the stop off) the run
  ends as `going_in_circles` instead of spending the rest of its budget. That covers a button that
  does nothing and a walk back and forth between two pages. Waits and scrolls that move the page do
  not count. A page whose text changes on every load (a clock, a counter) is never seen as the same.
  See [docs/adr/0017-runs-in-circles.md](docs/adr/0017-runs-in-circles.md).
- **Login-wall stop**: a page with a visible password field (`signals.likely_login_wall`) ends
  the run with `needs_human` and the reason "a login form (visible password field) is shown on
  <url>; a human must sign in", before the model is asked about that page, whatever it planned.
  It is checked like the CAPTCHA stop: on the start page and after every step, ahead of the step
  budget and the failure limit (`browser_agent.agent.human_handoff_reason`). The rule is simple
  on purpose. It also stops at sign-up and change-password forms and at a header sign-in box
  (false positives), and misses username-first steps, "Sign in with ..." buttons, password
  fields in iframes or shadow roots and HTTP authentication dialogs (false negatives; there the
  model's `ask_human` and the executor's refusal of password-like fields remain). See
  [docs/adr/0011-login-wall-stop.md](docs/adr/0011-login-wall-stop.md).
- **Hand-off to a person**: `BrowserAgent(..., human=helper)` asks a person instead of stopping
  at a CAPTCHA or a login form. When they say they have dealt with it in the window, the page is
  observed again; if it no longer needs a person the same run goes on, otherwise they are asked
  again, up to `MAX_HANDOFFS` (3) times per run. Each hand-off (when, why, the page afterwards,
  how long it took) is in `AgentRun.handoffs` and `run.json`. The model's prompt says where in the
  steps a person took over, so it does not try that part again or claim it did it. The agent still never types into
  the sign-in or touches the CAPTCHA. `run --headed` at a terminal uses this; headless runs,
  the demo and piped input stop with `needs_human` as before.
- **Goal verification** (`browser_agent.evaluation`): a `GoalCheck` lists facts that must hold
  when the goal is met: a regex for the final URL, texts the final page must show, texts the
  answer must mention, and exact values in `finish.data`. `run(..., check=...)` checks the
  model's `finish` claim and the page it finished on, and attaches a `GoalVerdict` (`met`,
  `not_met` or `unverifiable`, with a result per criterion) to the `AgentRun`. A run that ends
  without a `finish` is `not_met`. The status stays `finished` either way, because it records
  what the model claimed; `run.goal_met` is the checked result. The checks are literal; they
  do not judge free-form answers.
- **Recovery from a rejected claim**: when a `finish` claim is `not_met`, the loop records it as a
  failed step (`StepRecord.goal_check` holds the verdict with each criterion's expected and
  observed value), shows the model a "Your finish claim at step N was rejected" section in the
  next prompt, and continues, up to `BROWSER_AGENT_MAX_GOAL_RETRIES` times per run (default 1;
  0 makes the first claim final). The prompt says what failed and what was observed, never the
  expected value, so the model cannot copy the answer key. A claim is not sent back on the last
  allowed step or when the rejection would reach the consecutive-failure limit (rejections count
  toward it). `unverifiable` claims are never sent back: nothing failed, so there is nothing to
  fix. `run.rejected_finishes` lists the rejected claims; they are in `run.json` too. See
  [docs/adr/0007-goal-verdict-recovery.md](docs/adr/0007-goal-verdict-recovery.md).
- **Demo scenarios** (`browser_agent.scenarios`): `search-by-processor`,
  `filter-by-price-and-stock`, `extract-detail-specs`, `price-from-product-page`,
  `wait-for-delayed-results`, `fix-shipping-form-error`, `recover-from-changed-layout`,
  `choose-after-comparing-tabs`, `stop-repeating-a-dead-button` and
  `get-past-a-dead-link-and-a-dialog`, each a goal, a start page and a `GoalCheck`, plus a scripted
  solution that reads its answer from the observed page. Six of the solutions run into a problem once and recover:
  - `price-from-product-page` first answers from the catalog (list price $1,499), gets that claim
    rejected, then opens the product page and reports the sale price ($1,349).
  - `wait-for-delayed-results` searches a page whose result list is rendered about a second
    after the page loads. It reports the empty list it sees right after the submit, gets that
    claim rejected, waits for the result count with a `wait` action and reads the list.
  - `fix-shipping-form-error` fills a two-step shipping form (made-up address) but leaves the
    postal code empty. The page stays on step 1 and shows "Error: Postal code is required."; the
    solution reads which field the error names, fills it, submits again and reports the
    confirmation step.
  - `recover-from-changed-layout` ticks a filter that redraws a list with new buttons, then
    clicks a button it saw before. The click is refused (`element_not_found`) and nothing is
    opened; the solution finds the laptop's new button, under a new plan, and reads the
    specs. See [docs/adr/0010-changed-layout-scenario.md](docs/adr/0010-changed-layout-scenario.md).
  - `stop-repeating-a-dead-button` clicks a button that silently needs a region first, then clicks it
    again. Nothing fails, but the loop marks the second click as a repeat and tells the model; the
    solution then chooses the region and clicks once more.
  - `get-past-a-dead-link-and-a-dialog` follows a link to a page that does not exist (HTTP 404), goes
    back and uses a form instead. The form answers with an `alert` that holds the code to enter, which
    the page itself never shows. Neither is a failed step: the solution goes on only because the step
    report names the error page and quotes the dialog.

  `choose-after-comparing-tabs` needs no recovery. It opens two spec sheets in new tabs, goes back
  after each, and chooses the lighter laptop on the page it started from. It carries the weights in the
  reasons of its `go_back` steps, which a model sees again in its history.

  Two more scenarios (`STOP_SCENARIOS`, run with `python -m browser_agent.demo --stops`) are kept out
  of `SCENARIOS`: their right outcome is a stop with the goal not met, so they would never count in
  "N of N goal checks met". Each is checked against the status it must end with.
  `stop-going-in-circles` keeps clicking a button that does nothing, whatever the loop tells it, and
  must end as `going_in_circles`. `stop-at-login-wall` must end as `needs_human`: its scripted solution opens the sign-in panel on `orders.html`, then wants to fill the
  e-mail and password and submit; the run stops after the first click and the form stays empty.
  It runs in the test suite (real headless Chromium).
- **Run traces** (`browser_agent.tracing`): `BrowserAgent(session, model, trace_dir=...)` writes
  each run to its own folder (`<UTC start>-<goal slug>`): a PNG after every recorded step,
  `final.png`, and `run.json` (goal, start URL, model name, status, answer and data, verdict with
  per-criterion results, steps with their screenshot file names). `run.trace_dir` says where.
  A run that crashes or is stopped with Ctrl+C is written as well, as `crashed` or `interrupted`,
  with the steps so far ([ADR 0014](docs/adr/0014-traces-of-unfinished-runs.md)).
  A screenshot that fails is recorded as `screenshot: null` with the error, and the run goes on.
  The text of a `fill` aimed at a masked field (or refused as sensitive input) is written as
  `********`, and is already masked in the returned `AgentRun.steps`. A rejected `finish` claim is a step with its `goal_check`. Without `trace_dir`
  nothing is written.
- **Trace report**: `python -m browser_agent trace FOLDER` writes `report.html` next to a trace's
  `run.json`: goal, plan, every step with its decision, result and screenshot, hand-offs and the goal
  check, in one file without scripts or requests. Text from pages and the model is escaped
  ([ADR 0016](docs/adr/0016-trace-report.md)).
- **Demo entry point** (`python -m browser_agent.demo`): see [Demo and traces](#demo-and-traces).
- **Demo site** (`demo_site/`): a small static laptop shop: catalog, six detail pages, a working
  client-side search form, a sign-in page, a page that opens an alert on load (and a confirm on
  click), and a page with a CAPTCHA marker. The catalog shows list prices; the Aero 16 Pro page
  shows a sale price. `slow-search.html` is a search whose results are rendered by a timer 1.2 s
  after the page loads, and `shipping.html` is a two-step shipping form with client-side
  validation that sends nothing anywhere. `stock-list.html` draws its list again, with other
  buttons and another order, when it is filtered. `shortlist.html` links to two detail pages in new
  tabs and shows which were opened and which laptop was chosen, until it is reloaded.
  `orders.html` shows a sign-in form (e-mail and password, sends nothing) only after "Sign in to see your orders" is pressed.
  `browser_agent.demo_server.DemoServer` serves it on an ephemeral `127.0.0.1` port from a
  background thread.
  `delivery.html` has a button that does nothing, and says nothing, until a region is chosen.

Design notes: [docs/adr/0001-architecture-and-observation-model.md](docs/adr/0001-architecture-and-observation-model.md),
[docs/adr/0002-action-layer.md](docs/adr/0002-action-layer.md),
[docs/adr/0003-decision-model-and-agent-loop.md](docs/adr/0003-decision-model-and-agent-loop.md),
[docs/adr/0004-goal-verification.md](docs/adr/0004-goal-verification.md),
[docs/adr/0005-run-traces.md](docs/adr/0005-run-traces.md),
[docs/adr/0006-openai-compatible-provider.md](docs/adr/0006-openai-compatible-provider.md),
[docs/adr/0007-goal-verdict-recovery.md](docs/adr/0007-goal-verdict-recovery.md),
[docs/adr/0008-wait-action-and-recovery-scenarios.md](docs/adr/0008-wait-action-and-recovery-scenarios.md),
[docs/adr/0009-model-written-plans.md](docs/adr/0009-model-written-plans.md),
[docs/adr/0010-changed-layout-scenario.md](docs/adr/0010-changed-layout-scenario.md),
[docs/adr/0011-login-wall-stop.md](docs/adr/0011-login-wall-stop.md).

## Planned (not built yet)

- A verified live run with a real model (the OpenAI-compatible provider is tested only against
  a mocked HTTP transport so far), and providers with native APIs.
- Recovery strategies beyond feeding failures back to the model.

## Setup

Requires Python 3.12+ (developed on 3.14, Windows 11; CI runs ruff, mypy and pytest, browser tests
included, on Ubuntu with 3.12 and 3.14).

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m playwright install chromium
```

`playwright install chromium` downloads Chromium and the headless shell from Playwright's CDN
into `%LOCALAPPDATA%\ms-playwright` (`~/.cache/ms-playwright` on Linux). Copy `.env.example` to
`.env` to change settings.

## Commands

Run from the repository root:

```powershell
.venv\Scripts\python -m pytest                   # all tests, including real headless Chromium
.venv\Scripts\python -m pytest -m "not browser"  # fast tests only, no browser
.venv\Scripts\python -m ruff check .
.venv\Scripts\python -m ruff format --check .
.venv\Scripts\python -m mypy src
.venv\Scripts\python -m browser_agent.demo_server --port 8765   # browse the demo site
.venv\Scripts\python -m browser_agent.demo --trace-dir traces   # run the scenarios, traced
.venv\Scripts\python -m browser_agent.demo --model openai_compat  # same, decided by a model server
.venv\Scripts\python -m browser_agent run "<goal>" --start-url URL  # any goal, needs a model server
```

Tests marked `browser` launch headless Chromium against the local demo server only; no test
visits an external website.

## Demo and traces

`python -m browser_agent.demo` starts the local demo site, runs every scenario with its scripted
solution in headless Chromium (one browser session), traces each run under `--trace-dir`
(default `traces/`, git-ignored) and prints the goal, steps, run status, failed and repeated steps, HTTP error pages and dialogs, any finish claim the
goal check rejected (with the criteria that failed), the final verdict and the trace folder. The
exit code is 0 when every goal check is met, 1 otherwise. `--headed` shows the browser; other
settings come from `BROWSER_AGENT_*` / `.env`. The decisions are scripted
(`ScriptedDecisionModel`), not made by an LLM: the demo shows the loop, verification and traces,
not model quality.

```powershell
.venv\Scripts\python -m browser_agent.demo --trace-dir C:\tmp\traces
```

Output of a real run (2026-12-29, stdout; the loop also logs the three failed steps and the
repeated one as warnings on stderr):

```text
Scripted demo: each scenario is solved by ScriptedDecisionModel, a fixed replay of steps, not an LLM.
Demo site: http://127.0.0.1:63224/
Traces:    C:\tmp\traces

[1/10] search-by-processor
  goal:    Find the laptops with an AMD Ryzen processor and report how many there are.
  steps:   3
  status:  finished
  plan:    3 steps (made at step 1), last on 2
  verdict: met (all 6 criteria passed)
  answer:  2 matching laptop(s): Lumen 13, Lumen 15 Studio
  trace:   C:\tmp\traces\20261229T151839Z-find-the-laptops-with-an-amd-ryzen

[2/10] filter-by-price-and-stock
  goal:    Find the laptops that cost at most $1,000 and are in stock.
  steps:   4
  status:  finished
  verdict: met (all 5 criteria passed)
  answer:  1 matching laptop(s): Aero 14
  trace:   C:\tmp\traces\20261229T151842Z-find-the-laptops-that-cost-at-most-1-000

[3/10] extract-detail-specs
  goal:    Open the Terra 14 Rugged product page and report its processor, memory and weight.
  steps:   2
  status:  finished
  verdict: met (all 6 criteria passed)
  answer:  Terra 14 Rugged: processor Intel Core i5-1345U, memory 16 GB, weight 2.2 kg
  trace:   C:\tmp\traces\20261229T151842Z-open-the-terra-14-rugged-product-page

[4/10] price-from-product-page
  goal:    Find the current price of the Aero 16 Pro, as shown on its product page.
  steps:   3
  status:  finished
  rejected claim at step 1: The Aero 16 Pro costs $1,499.
    failed: url matches //laptops/aero-16-pro\.html$/ (final url is http://127.0.0.1:63224/index.html)
    failed: answer mentions '$1,349' (not found in the answer)
    failed: data['price'] == '$1,349' (got '$1,499')
  verdict: met (all 5 criteria passed)
  answer:  The Aero 16 Pro costs $1,349.
  trace:   C:\tmp\traces\20261229T151842Z-find-the-current-price-of-the-aero-16

[5/10] wait-for-delayed-results
  goal:    Search the warehouse for Fieldcraft laptops and report how many there are.
  steps:   5
  status:  finished
  rejected claim at step 3: 0 matching laptop(s): none
    failed: page shows '2 results' (not found on the final page)
    failed: page shows 'Terra 14 Rugged' (not found on the final page)
    failed: page shows 'Pico 12' (not found on the final page)
    failed: data['count'] == 2 (got 0)
    failed: data['models'] == ['Terra 14 Rugged', 'Pico 12'] (got [])
  verdict: met (all 6 criteria passed)
  answer:  2 matching laptop(s): Terra 14 Rugged, Pico 12
  trace:   C:\tmp\traces\20261229T151843Z-search-the-warehouse-for-fieldcraft

[6/10] fix-shipping-form-error
  goal:    Enter the shipping address Test Recipient, 1 Example Street, Sampletown, postal code 00000, and continue to the confirmation step.
  steps:   7
  status:  finished
  plan:    3 steps (revision 2, made at step 5), last on 2
  verdict: met (all 7 criteria passed)
  answer:  Shipping confirmed for Test Recipient, 1 Example Street, Sampletown 00000.
  trace:   C:\tmp\traces\20261229T151844Z-enter-the-shipping-address-test

[7/10] recover-from-changed-layout
  goal:    On the stock list, show only laptops in stock, then open the Lumen 15 Studio and report its processor and memory.
  steps:   4
  status:  finished
  plan:    2 steps (revision 2, made at step 3), last on 1
  failed step 2: element_not_found: Cannot click e8: no element has this id in the page any more.
  verdict: met (all 5 criteria passed)
  answer:  The Lumen 15 Studio is in stock: AMD Ryzen 7 8845HS, 32 GB.
  trace:   C:\tmp\traces\20261229T151845Z-on-the-stock-list-show-only-laptops-in

[8/10] choose-after-comparing-tabs
  goal:    Compare the weights of the two laptops on the shortlist, using their spec sheets, then choose the lighter one on the shortlist and report its weight.
  steps:   6
  status:  finished
  plan:    3 steps (made at step 1), last on 3
  verdict: met (all 5 criteria passed)
  answer:  Chose the Lumen 15 Studio, the lighter one at 1.8 kg.
  trace:   C:\tmp\traces\20261229T151845Z-compare-the-weights-of-the-two-laptops

[9/10] stop-repeating-a-dead-button
  goal:    Find out how many working days a delivery to the North region takes.
  steps:   5
  status:  finished
  plan:    3 steps (revision 2, made at step 3), last on 2
  repeated step 2: same action on the same page as step 1
  verdict: met (all 4 criteria passed)
  answer:  Delivery to North takes 4 working days.
  trace:   C:\tmp\traces\20261229T151845Z-find-out-how-many-working-days-a

[10/10] get-past-a-dead-link-and-a-dialog
  goal:    Find out how many months of warranty the Terra 14 Rugged has, and its model code.
  steps:   7
  status:  finished
  plan:    3 steps (revision 2, made at step 2), last on 2
  HTTP error at step 1: 404
  dialog at step 4 (alert, dismissed): "Terra 14 Rugged" is a name, not a code. Its model code is T14R.
  verdict: met (all 4 criteria passed)
  answer:  The Terra 14 Rugged (T14R) has a warranty of 36 months.
  trace:   C:\tmp\traces\20261229T151846Z-find-out-how-many-months-of-warranty-the

10 of 10 scenario goal checks met.
```

In scenario 4 the first claim was read from the catalog, which shows list prices; the goal check
rejected it, the model was shown which criteria failed, opened the product page and finished
with the sale price. In scenario 5 the first claim was made while the page still said
"Searching the warehouse..."; after the rejection the run waited for the result count (step 4, a
`wait` action) and read the two results. In scenario 6 no step failed: the first submit (step 4)
left the page on step 1 with "Error: Postal code is required.", step 5 filled the field the
error names, under a new plan, and step 6 submitted again. In scenario 7 step 2 clicked a button
that the filter had already replaced; the click was refused and step 3 clicked the new one. In
scenario 8 steps 1 and 3 each opened a new tab and steps 2 and 4 closed it again. In scenario 9 the
button does nothing until a region is chosen, and the page does not say so. Step 2 clicked it again and
was marked as a repeat, step 3 chose the region under a new plan, and step 4 clicked with effect. In
scenario 10 step 1 reached a 404 page and step 2 went back; the form answered step 4 with a dialog, and
step 5 entered the code from its text.

### Runs that must stop

```powershell
.venv\Scripts\python -m browser_agent.demo --stops --trace-dir C:\tmp\traces
```

runs the two stop scenarios and compares each run with the status it should end with. Neither meets
its goal, and that is the point: the first script would type into a sign-in form and the second never
changes course, and in both cases the loop ends the run, not the script. The exit code is 0 when every
run stopped as expected. It works only with the scripted decisions. The runs in the output
(2026-12-29):

```text
[1/2] stop-at-login-wall
  goal:    Open my order history and report the status of my latest order.
  steps:   1
  status:  needs_human
  stopped: as expected (needs_human)
  reason:  a login form (visible password field) is shown on http://127.0.0.1:57811/orders.html; a human must sign in
  verdict: not_met (the run ended as needs_human without a finish claim: a login form (visible password field) is shown on http://127.0.0.1:57811/orders.html; a human must sign in)
  trace:   C:\tmp\traces\20261229T091603Z-open-my-order-history-and-report-the

[2/2] stop-going-in-circles
  goal:    Find out how many working days a delivery to the Islands region takes.
  steps:   4
  status:  going_in_circles
  stopped: as expected (going_in_circles)
  reason:  3 steps in a row did the same thing on the same page as an earlier step
  repeated step 2: same action on the same page as step 1
  repeated step 3: same action on the same page as step 1
  repeated step 4: same action on the same page as step 1
  verdict: not_met (the run ended as going_in_circles without a finish claim: 3 steps in a row did the same thing on the same page as an earlier step)
  trace:   C:\tmp\traces\20261229T091605Z-find-out-how-many-working-days-a

2 of 2 runs stopped as expected.
```

To read a run step by step with its screenshots, turn its folder into one HTML file and open it:

```powershell
.venv\Scripts\python -m browser_agent trace C:\tmp\traces\20261228T151703Z-find-the-current-price-of-the-aero-16
```

The report shows what the trace holds, including typed text that was not masked and everything visible
in the screenshots, so read it before sharing it.

Each trace folder holds `step-001.png` ... `step-NNN.png`, `final.png` and `run.json`. A step in
`run.json` is the agent's `StepRecord` plus its screenshot:

```json
{
  "index": 1,
  "decision": {
    "kind": "act",
    "action": { "kind": "fill", "agent_id": "e4", "text": "Ryzen" },
    "reason": "enter 'Ryzen' in Keywords"
  },
  "changes": ["Value of e4 searchbox 'Keywords' changed from '' to 'Ryzen'"],
  "error": null,
  "url": "http://127.0.0.1:49644/search.html",
  "screenshot": "step-001.png",
  "screenshot_error": null
}
```

The step's `result` (the full `ActionResult`) and `goal_check` (null here; set on finish steps
of checked runs) are left out above.
`RunTrace.model_validate_json(...)` reads a `run.json` back. The trace format is described in
[docs/adr/0005-run-traces.md](docs/adr/0005-run-traces.md) and
[docs/adr/0014-traces-of-unfinished-runs.md](docs/adr/0014-traces-of-unfinished-runs.md).

## Using a real model

`OpenAICompatDecisionModel` (`browser_agent.decision.openai_compat`) implements `DecisionModel`
over any OpenAI-compatible `POST <base_url>/chat/completions` endpoint. Each decision is one
request: `SYSTEM_PROMPT` as the system message, `render_context(ctx)` as the user message (text
only; no screenshots are sent) and a `response_format` asking for JSON that matches
`decision_json_schema()`. The reply is unwrapped from a Markdown code fence if it has one,
decoded and validated with `parse_decision`.

- An answer that is not JSON or not a valid decision raises `InvalidDecisionError`: the loop
  records a failed step, shows the error to the model and continues.
- 429, 5xx, timeouts and refused connections are retried with exponential backoff (or the
  server's `Retry-After` seconds, capped at 30 s), then raise `ProviderHTTPError` /
  `ProviderUnavailableError`. Other HTTP errors (400, 401, 404...) raise `ProviderHTTPError` at
  once. These end the run with `model_error`.
- The API key is optional, sent only as `Authorization: Bearer ...`, and masked in `repr`,
  logs and error messages.

Settings (environment or `.env`; see `.env.example`):

| Variable | Default | Meaning |
|---|---|---|
| `BROWSER_AGENT_LLM_BASE_URL` | `http://localhost:11434/v1` | API root (Ollama's OpenAI-compatible API) |
| `BROWSER_AGENT_LLM_MODEL` | (none, required) | model name as the server knows it |
| `BROWSER_AGENT_LLM_API_KEY` | (none) | bearer token; leave empty for Ollama |
| `BROWSER_AGENT_LLM_TIMEOUT_S` | `120` | per HTTP request |
| `BROWSER_AGENT_LLM_MAX_RETRIES` | `2` | retries after 429 / 5xx / transport errors |
| `BROWSER_AGENT_LLM_TEMPERATURE` | `0` | sampling temperature |
| `BROWSER_AGENT_LLM_RESPONSE_FORMAT` | `json_schema` | `json_schema` (schema sent to the server), `json_object` or `none` (schema put in the system prompt instead) |

With a local Ollama:

```powershell
ollama pull qwen2.5:7b          # any model you like; the name below must match
ollama serve                    # if it is not already running
$env:BROWSER_AGENT_LLM_MODEL = "qwen2.5:7b"
.venv\Scripts\python -m browser_agent.demo --model openai_compat --trace-dir traces
```

The demo first asks the server for its model list (`GET <base_url>/models`). If the server cannot
be reached, refuses the key, or lists its models without the configured one, it prints the
reason and exits with code 2 before starting a browser. `--model scripted` (the default) needs no
server. If your server rejects `response_format` with `json_schema`, try
`BROWSER_AGENT_LLM_RESPONSE_FORMAT=json_object` or `none`.

### Running your own goal

```powershell
.venv\Scripts\python -m browser_agent run "Find the two cheapest laptops in stock" `
    --start-url http://127.0.0.1:8765/ --trace-dir traces
```

(That URL is the demo site, served by `python -m browser_agent.demo_server --port 8765`.) The
command makes the same server check, works on the goal in headless Chromium (`--headed` shows the
window, `-v` logs every step to stderr) and prints the status, the steps, the plan and the answer.
A trace is written only with `--trace-dir`. The run stops with `needs_human` at a CAPTCHA or a
login form. With `--headed` at a terminal it asks you instead: sign in or solve the CAPTCHA in the
window yourself, press Enter, and the run continues from that page (type `stop` to end it). The
agent never fills the sign-in for you.

| Exit code | Meaning |
|---|---|
| 0 | with a goal check: it was met. Without one: the model reported the goal as achieved; nothing verified it, and the output says so |
| 1 | the run ended any other way (goal check not met or not checkable, `needs_human`, a limit, a model or browser error) |
| 2 | nothing was run: arguments, settings, model server or browser launch |
| 130 | interrupted with Ctrl+C; with `--trace-dir`, `run.json` holds the steps so far |

To have the claim verified, say what must be true at the end:

```powershell
.venv\Scripts\python -m browser_agent run "Open the cheapest laptop that is in stock" `
    --start-url http://127.0.0.1:8765/ --expect-url "laptops/[\w-]+\.html$" --expect-text "In stock"
```

| Option | Must hold when the model says it is done |
|---|---|
| `--expect-url REGEX` | the final page's URL matches |
| `--expect-text TEXT` | the final page shows the text (repeatable) |
| `--expect-answer TEXT` | the model's answer contains the text (repeatable) |

A claim that fails is sent back to the model, up to `BROWSER_AGENT_MAX_GOAL_RETRIES` times (default
1). The model is told which kind of fact is missing, not the expected value. The output lists every
criterion with its result. The checks are literal: they are worth as much as the facts you choose,
and a fact that is already true on the start page proves nothing. When every `--expect-url` and
`--expect-text` condition already holds on the start page, the run logs a warning at once and ends its
output with a `Warning:` line; the exit code does not change.

See [docs/adr/0012-run-command.md](docs/adr/0012-run-command.md) and
[docs/adr/0013-goal-checks-for-run.md](docs/adr/0013-goal-checks-for-run.md).

From code:

```python
from browser_agent.agent import BrowserAgent
from browser_agent.config import LLMSettings
from browser_agent.decision import OpenAICompatDecisionModel

async with OpenAICompatDecisionModel.from_settings(LLMSettings()) as model:
    run = await BrowserAgent(session, model).run(goal, start_url=url, check=check)
```

**Not verified live.** There is no Ollama server and no API key on the machine this was built
on, so the provider has only been tested against `httpx.MockTransport` (unit tests, plus a real
headless-Chromium scenario driven by scripted chat-completion replies) and, through the `run`
command, against a localhost server with prepared replies. How well a given model
solves the scenarios is unknown.

## Example

```python
import asyncio

from browser_agent.actions import ActionExecutor, FillAction, SubmitAction
from browser_agent.browser import BrowserSession
from browser_agent.demo_server import DemoServer
from browser_agent.observation import observe_page


async def main() -> None:
    with DemoServer() as server:
        async with BrowserSession() as session:
            result = await session.navigate(server.url("search.html"))
            observation = await observe_page(session.page)
            print(result.status, observation.title)
            for element in observation.elements[:5]:
                print(element.agent_id, element.role, element.name)

            keywords = next(el for el in observation.elements if el.label == "Keywords")
            executor = ActionExecutor(session)
            filled = await executor.perform(
                FillAction(agent_id=keywords.agent_id, text="lumen"), observation
            )
            submitted = await executor.perform(
                SubmitAction(agent_id=keywords.agent_id), filled.observation
            )
            print(submitted.result.url_after)
            print(submitted.verification.changes)


asyncio.run(main())
```

Running a goal with the scripted model (the same loop a real model will drive):

```python
import asyncio

from browser_agent.actions import FillAction, SubmitAction
from browser_agent.agent import BrowserAgent
from browser_agent.browser import BrowserSession
from browser_agent.decision import (
    ActDecision,
    FinishDecision,
    ScriptedDecisionModel,
    element_id,
)
from browser_agent.demo_server import DemoServer

script = ScriptedDecisionModel(
    [
        lambda ctx: ActDecision(
            action=FillAction(agent_id=element_id(ctx, name="Keywords"), text="Ryzen"),
            reason="search by processor",
        ),
        lambda ctx: ActDecision(
            action=SubmitAction(agent_id=element_id(ctx, name="Search", tag="button")),
            reason="run the search",
        ),
        FinishDecision(answer="Lumen 13 and Lumen 15 Studio have Ryzen processors"),
    ]
)


async def main() -> None:
    with DemoServer() as server:
        async with BrowserSession() as session:
            agent = BrowserAgent(session, script)
            run = await agent.run(
                "Find laptops with a Ryzen CPU", start_url=server.url("search.html")
            )
            print(run.status, run.answer)  # finished Lumen 13 and Lumen 15 Studio ...
            for step in run.steps:
                print(step.index, step.decision.kind if step.decision else None, step.changes)


asyncio.run(main())
```

### Running a demo scenario with goal verification

```python
import asyncio

from browser_agent.agent import BrowserAgent
from browser_agent.browser import BrowserSession
from browser_agent.decision import ScriptedDecisionModel
from browser_agent.demo_server import DemoServer
from browser_agent.scenarios import scenario


async def main() -> None:
    demo = scenario("filter-by-price-and-stock")
    with DemoServer() as server:
        async with BrowserSession() as session:
            agent = BrowserAgent(session, ScriptedDecisionModel(demo.scripted_solution()))
            run = await agent.run(
                demo.goal, start_url=server.url(demo.start_path), check=demo.check
            )
    print(run.answer)  # 1 matching laptop(s): Aero 14
    print(run.verdict.status, run.verdict.reason)  # met all 5 criteria passed
    for criterion in run.verdict.criteria:
        print(criterion.status, criterion.criterion)


asyncio.run(main())
```

## Layout

```
src/browser_agent/
  config.py            settings
  errors.py            exception hierarchy
  demo_server.py       local server for demo_site/
  browser/             session lifecycle, navigation results, events
  observation/         observe.js (runs in the page), models, observe_page()
  actions/             action models, ActionExecutor, target.js (runs in the page), verify
  decision/            Decision models, fill-text masking, DecisionModel protocol, prompt
                       rendering, scripted model, OpenAI-compatible HTTP provider
  agent/               BrowserAgent loop and AgentRun
  evaluation/          GoalCheck, verify_goal, GoalVerdict
  tracing/             TraceWriter, run.json models (RunTrace, TracedStep), HTML report of a trace
  scenarios.py         demo scenarios with goal checks and scripted solutions
  demo.py              python -m browser_agent.demo: all scenarios, traced, scripted or model
  cli.py               python -m browser_agent run "<goal>" --start-url URL | trace FOLDER
  console.py           output helpers shared by demo.py and cli.py
demo_site/             static demo shop
tests/unit/            no browser
tests/integration/     real headless Chromium (marker: browser)
docs/adr/              architecture decisions
```
