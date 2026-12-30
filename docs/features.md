# What each part does

The parts of `browser_agent` in the order a run uses them, with the rules they follow. The
[README](../README.md) shows how to run it, and the [decision records](adr/) say why it is built this way.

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
    [ADR 0015](adr/0015-new-tabs.md).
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
    See [adr/0008-wait-action-and-recovery-scenarios.md](adr/0008-wait-action-and-recovery-scenarios.md).
- **Decisions** (`browser_agent.decision`): the `DecisionModel` protocol
  (`decide(context) -> Decision`) that every decision maker implements. A decision is one of
  `act` (one typed action plus a reason), `finish` (answer and structured data) or `ask_human`
  (reason). Raw model output is validated with `parse_decision`; an invalid answer raises
  `InvalidDecisionError` and is never executed. `render_context` turns the goal, the recent
  steps and the current page into a compact prompt (one line per element, masked values never
  shown), and `decision_json_schema()` gives the schema for structured-output modes.
  `ScriptedDecisionModel` replays a fixed script; it is not a language model. Script steps can be
  functions of the context, so they can look elements up by name (`element_id(ctx,
  name="Keywords")`) the way a model reads ids from the observation.
  `OpenAICompatDecisionModel` sends the same prompt to an OpenAI-compatible
  `/chat/completions` endpoint (see [Using a real model](../README.md#using-a-real-model)).
- **Plans** (`browser_agent.decision.plan`): an `act` decision can carry `plan` (up to 10 short
  steps) and `plan_step` (the one it works on). The loop keeps the plan, shows it in every later
  prompt with the current step marked, and after a failed step reminds the model that it can send
  a new one. The plan is the model's own note: the loop never executes it, and a wrong `plan_step`
  is ignored rather than blocking the action. `run.plan` and `run.json` hold the final version;
  earlier ones are in the steps that set them. See
  [adr/0009-model-written-plans.md](adr/0009-model-written-plans.md).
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
  See [adr/0017-runs-in-circles.md](adr/0017-runs-in-circles.md).
- **Login-wall stop**: a page with a visible password field (`signals.likely_login_wall`) ends
  the run with `needs_human` and the reason "a login form (visible password field) is shown on
  <url>; a human must sign in", before the model is asked about that page, whatever it planned.
  It is checked like the CAPTCHA stop: on the start page and after every step, ahead of the step
  budget and the failure limit (`browser_agent.agent.human_handoff_reason`). The rule is simple
  on purpose. It also stops at sign-up and change-password forms and at a header sign-in box
  (false positives), and misses username-first steps, "Sign in with ..." buttons, password
  fields in iframes or shadow roots and HTTP authentication dialogs (false negatives; there the
  model's `ask_human` and the executor's refusal of password-like fields remain). See
  [adr/0011-login-wall-stop.md](adr/0011-login-wall-stop.md).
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
  [adr/0007-goal-verdict-recovery.md](adr/0007-goal-verdict-recovery.md).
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
    specs. See [adr/0010-changed-layout-scenario.md](adr/0010-changed-layout-scenario.md).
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
  with the steps so far ([ADR 0014](adr/0014-traces-of-unfinished-runs.md)).
  A screenshot that fails is recorded as `screenshot: null` with the error, and the run goes on.
  The text of a `fill` aimed at a masked field (or refused as sensitive input) is written as
  `********`, and is already masked in the returned `AgentRun.steps`. A rejected `finish` claim is a step with its `goal_check`. Without `trace_dir`
  nothing is written.
- **Trace report**: `python -m browser_agent trace FOLDER` writes `report.html` next to a trace's
  `run.json`: goal, plan, every step with its decision, result and screenshot, hand-offs and the goal
  check, in one file without scripts or requests. Text from pages and the model is escaped
  ([ADR 0016](adr/0016-trace-report.md)).
- **Demo entry point** (`python -m browser_agent.demo`): see [Demo and traces](../README.md#demo-and-traces).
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
