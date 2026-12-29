# ADR 0011: The loop stops at a login wall

- Status: accepted
- Date: 2026-12-17
- Supersedes: the login-wall bullet of ADR 0003, decision 3

## Context

ADR 0003 let a login wall through: the prompt flagged a visible password field and the model was
expected to answer `ask_human`, while the executor refused to type into password fields (ADR 0002).
That is enough for the scripted scenarios, but not for the planned `run` command, which points a
model at any site. A model that ignores the flag still gets turns on a sign-in page: it can type a
username or e-mail address from the goal, press "Sign in with ...", or work around the form. The
project's stance (ADR 0001) is that the agent never gets past authentication by itself, so this
has to hold whatever the model decides, the same way the CAPTCHA stop does.

## Decisions

### 1. The signal is a visible password input

`PageSignals.likely_login_wall` stays what it was: a visible `input[type=password]` in the main
frame (`observe.js`). It is one fact a reader can check by looking at the page, and it is exactly
the field the executor already refuses to type into, so the stop and the refusal agree.

A wider rule (a form whose fields look like credentials: an e-mail or username input next to a
"Sign in" or "Continue" button, `autocomplete="username"`) was not taken. Newsletter boxes,
checkout and search forms look the same, so it would stop ordinary runs, and its matches would be
hard to explain in a trace.

Trade-off, written down so it is not rediscovered:

- False positives (the run stops although the goal did not need a sign-in): sign-up and
  change-password forms, a sign-in box in a header shown on every page, and a page that opens a
  sign-in panel. On a site with an always-visible header sign-in box, every run stops on its first
  page. The error is on the safe side; there is no opt-out setting yet.
- False negatives (the model keeps deciding on a sign-in page): username-first flows before the
  password step, "Sign in with ..." buttons and magic-link pages with no password input, password
  inputs inside iframes or shadow roots (not observed), inputs hidden with `opacity: 0`, and HTTP
  authentication dialogs. There, the model's `ask_human`, the prompt and the executor's refusal of
  password, one-time-code and card fields are what remains.

### 2. The loop checks it like a CAPTCHA, before the model is asked

`human_handoff_reason(observation)` returns the reason a page must go to a human, or `None`. A
CAPTCHA is named first, then the login form. The loop calls it on the start page and after every
step, and ends the run with `needs_human` and the reason
`a login form (visible password field) is shown on <url>; a human must sign in`. The model is not
asked on that page, so it has no turn to fill the form, whatever it planned.

The check after a step now runs before the step budget and the consecutive-failure limit. Before,
a run whose last allowed step opened a CAPTCHA page ended as `step_budget_exhausted`; now it ends as
`needs_human`, for CAPTCHA and login alike, because that is the more useful thing to tell a person.

### 3. The existing status, no new one

`needs_human` already means "a person has to act before this can go on", and callers (the demo,
the planned `run` command) handle it. A separate `needs_login` status would add a case to every
consumer for no new behaviour; the reason text names the login and the URL. The stop is recorded
like the CAPTCHA stop: no extra step, the run's `status`, `reason`, `final_url` and a not-met
verdict (when a check was given) in `AgentRun` and `run.json`, plus the final screenshot.

### 4. The scenario is kept out of `SCENARIOS`

`demo_site/orders.html` hides its sign-in form behind a "Sign in to see your orders" button, so the
page has no visible password field when it loads. The scenario `stop-at-login-wall`
(`STOP_AT_LOGIN_WALL`) has a scripted solution that clicks the button, fills the e-mail and the
password, submits and claims an answer. The run stops after the click, with the form empty. It
shows the stop after an action on the same document, not just on a start page.

It is not in `SCENARIOS`, which the demo runs and sums as "N of N goal checks met". Its correct
outcome is a hand-off with the goal not met, so adding it would make that count never complete
(or need a second kind of expected outcome in the demo). It runs in the test suite instead, as a
real headless-Chromium test, a traced run and a unit test that keeps it out of `SCENARIOS`.

## Consequences

- No model gets a turn on a page with a visible password field. The "this page has a password
  field" line in the prompt is now only reachable through a custom loop; it is kept because the
  renderer is also used on its own.
- A sensitive-input refusal can no longer be reached through the loop with a password field, only
  with one-time-code or card fields; the trace-masking test now uses a one-time-code field.
- The heuristic's misses are listed above; the executor's refusal stays the last line of defence.

## Addendum (2026-12-21): hand-off to a person who can see the window

A stop is the right end for headless runs and for the demo, but with `run --headed` the person who
started the run is at the window and can sign in or solve the CAPTCHA themselves. `BrowserAgent`
now takes an optional `HumanHelper` (`async (reason, url) -> bool`). At each point where the loop
used to stop for a CAPTCHA or a login form (start page, after a step), it asks the helper instead:

- `False` (the person types `stop`, or input ends) ends the run as before, with "; the person
  ended the run" added to the reason.
- `True` re-observes the page. If neither signal is left, the same run goes on from that page:
  the model's next decision sees it, and the step budget and history are unchanged. If a signal
  is still there, the person is asked again, at most `MAX_HANDOFFS` (3) times per run, so a
  scripted or confused helper cannot keep the run waiting forever.

Each answer is a `HumanHandoff` in `AgentRun.handoffs` and in `run.json` (a new field with an
empty default, so older traces still load; `format_version` stays 2, as for `warnings`). It is not
a `StepRecord`: step indices are the model's budget and its history, and a hand-off is neither.
The model is not told that a person intervened; it sees the page as it is (changed by the addendum of
2026-12-22 below).

Only page signals are handed over. `ask_human` decisions and a refused sensitive input still end
the run: the first is the model's own request, and the second means the model tried to type
something only the person may type. The CLI gives a helper only with `--headed` and a terminal on
stdin (`human_helper`); input is read on a daemon thread, so Ctrl+C while waiting stops the run at
once.

## Addendum (2026-12-22): the model is told about a hand-off

After a hand-off the model saw a page it had not asked for: its last step opened a sign-in, and the next
observation was the signed-in home page. Nothing explained the jump, which invites it to open the
sign-in again or to report that it signed in.

- `DecisionContext.handoffs` carries the hand-offs of the run so far, and the prompt puts one line for
  each `resumed` one between the steps where it happened. `still_blocked` answers are left out: the
  person was asked again before the model was, and `stopped` ends the run.
- The line stays in every later prompt, and is kept when its step is older than the history window. Each
  decision is a new request without memory, so a line shown once would be forgotten one step later. At
  most `MAX_HANDOFFS` lines can appear.
- The line does not claim that the person signed in, only that the page no longer needs them. It does
  not repeat the address the run resumed on, which after a sign-in can hold a one-time code; that
  address is in the prompt only while it is the current page.
- `HumanHandoff` moved to `browser_agent.decision.models`, next to `StepRecord`;
  `browser_agent.agent` still exports it. Whether a real model follows the line is unmeasured.

## Addendum (2026-12-29): the stop in the demo

Decision 4 left the scenario out of the demo because it would need a second kind of expected outcome. That
now exists: `Scenario.expected_status` names how a correct run ends, and `python -m browser_agent.demo
--stops` runs `STOP_SCENARIOS` (this one and `stop-going-in-circles`, ADR 0017) with a count of their own,
"N of N runs stopped as expected". `SCENARIOS` and its goal-check count are unchanged. A run passes only if
it has the expected status and its goal is not met, so a login wall that is passed by accident fails the
demo. `--stops` refuses `--model openai_compat`: a real model that behaves well never reaches the second
stop, so the expected status says nothing about it.
