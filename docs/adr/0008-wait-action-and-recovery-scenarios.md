# ADR 0008: A bounded wait action and two recovery scenarios

- Status: accepted
- Date: 2026-12-14

## Context

Every action so far ends within one animation frame of the page reacting (ADR 0002), and the
loop observes right after it. Content that a page renders later, from a timer or a slow request,
was therefore invisible to the agent: it saw the loading state, and its only choices were to
answer from it or to spend steps on actions it did not need, hoping the page caught up. The demo
scenarios also showed one kind of recovery only, a rejected `finish` claim (ADR 0007), and none
where the page itself reports a problem that the agent has to read and fix.

## Decisions

### 1. `wait` is an action like the others

`WaitAction` (`kind: "wait"`) joins the discriminated union, so it goes through `parse_action`,
the decision JSON schema, `ActionExecutor.perform`, `verify_action`, the step history and the
traces without a special path. It has two fields:

- `timeout_ms` (default 2000, 1 to 60000): the longest time to wait.
- `text` (optional, at most 200 characters): visible text to wait for.

With `text`, the executor polls the page's visible text every 100 ms and returns as soon as it
contains the text. The comparison is the one goal checks use: case-insensitive on
whitespace-collapsed text. Without `text` the action waits the whole time. The system prompt and
the schema description both tell the model to give the text it expects, because a wait with a
condition ends early, and its result says whether the condition held.

A selector or element id was not offered as a condition: agent ids only exist for elements that
were already observed, and the content a wait is for has not been observed yet. Text is what the
model can predict from the goal and the loading state.

### 2. The result says how the wait ended; a missed condition is data

`ActionResult.wait` is a `WaitOutcome`: the limit that applied, whether it was cut by the cap,
the time waited and `condition_met` (`None` for a wait without text). When the text does not
appear in time the result is a failed `ActionResult` with the new failure kind `wait_timed_out`
(`WaitTimedOutError` through `raise_for_error()`), not an exception. This follows ADR 0002: the
page's state did not allow the action, and the model can react, by waiting again, reloading or
reporting that the content never came. The outcome is kept on the failed result too.

In the loop a timed-out wait is an ordinary failed step: it is shown to the model and counts
toward the consecutive-failure limit, which stops a model that only waits.

`verify_action` reports the page difference as for any action (text changed, elements appeared)
and sets `wait_condition_met`. A met condition adds one sentence to `changes` ("Waited 1185 ms
until the page showed 'result'"), so the model sees it in the step history.

### 3. The time is capped by a setting, not by the model

`BROWSER_AGENT_MAX_WAIT_MS` (`BrowserSettings.max_wait_ms`, default 5000, at most 60000) bounds
one wait. A longer `timeout_ms` is cut to it and the outcome says so (`capped: true`); it is not
rejected, because the model cannot know the setting and "wait as long as allowed" is a
reasonable request. The total time a run can spend waiting is bounded by `max_wait_ms` times
`max_steps`.

### 4. Waiting never gets past a human hand-off

Some challenge pages clear by themselves after a delay, so an unconditional wait could be used
to sit one out. The executor therefore refuses a `wait` with `captcha_blocked` (a human
hand-off, which ends the run as `needs_human`) when the observation the action was chosen from
shows a CAPTCHA, and when a CAPTCHA element is in the live page before the wait or at any poll
during it. A wait without text checks before and after its sleep. The loop's own check on every
new observation (ADR 0003) still applies after the wait.

`wait` touches no element and types nothing, so it has no way to interact with a login form; the
refusal to type into password fields is unchanged.

### 5. Two demo pages and two scenarios that recover

- `slow-search.html` is a search whose result list is rendered by a timer 1.2 s after the page
  loads; until then the status line reads "Searching the warehouse...".
  `wait-for-delayed-results` submits the search, claims the (empty) list it sees, gets the claim
  rejected by the goal check, waits for the status line's "result" and reads the list.
- `shipping.html` is a two-step form with client-side validation and made-up values. The page
  names the first invalid field in an error line ("Error: Postal code is required.") and only
  shows the confirmation step for a valid form. `fix-shipping-form-error` submits with the
  postal code left empty, reads from the page which field the error names, fills that field and
  submits again. No step of this run fails: the first submit is a successful action whose effect
  is an error message, which is the case the agent has to notice by reading the page.

Both scripted solutions read their state from the observed page (the listed links, the error
line, the confirmation table); the step that fixes the form raises if the page shows no error.

## Consequences

- The scripted "read too early" claim uses the run's goal retry (ADR 0007), so
  `wait-for-delayed-results` is not met with `BROWSER_AGENT_MAX_GOAL_RETRIES=0`. A model that
  notices the loading state can wait first and keep the retry.
- A wait only sees the main frame's visible text, like the observation. Content inside iframes
  or behind a click cannot be waited for by text.
- The 100 ms polling adds up to that much delay to a met condition, and a page that never
  answers a poll is treated as "not shown yet" until the limit.
- The CAPTCHA check during a wait looks for CAPTCHA elements, not for the text and iframe
  markers the observation also uses; those are caught by the loop on the next observation.
- The demo takes about 1.2 s longer because of the delayed page.
- How a real model uses `wait` is unmeasured, like the rest of the model-dependent behaviour.
