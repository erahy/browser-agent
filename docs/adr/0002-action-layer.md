# ADR 0002: Action layer

- Status: accepted
- Date: 2026-12-04

## Context

The agent picks an element from an observation and asks for something to happen to it. The
action layer has to turn that request into a Playwright call, tell the agent precisely why it
could not, and describe what changed so the next step can be chosen. ADR 0001 established
`data-agent-id` targeting and the rule that HTTP errors are data while timeouts are exceptions.

## Decisions

### Typed actions, discriminated on `kind`

`click`, `fill`, `select`, `check`, `uncheck`, `scroll`, `submit`, `press`, `navigate` and
`go_back` are frozen pydantic models with `extra="forbid"`, combined in one union discriminated
on `kind`. A model's tool call is validated with `parse_action()`, so malformed output (unknown
kind, extra fields, an `agent_id` that is not `e<n>`, a `select` with both or neither of value
and label, a non-http URL) is rejected before it reaches the browser. Nothing that weakens a
safety rule (such as typing into a password field) can be expressed in an action.

### Stale ids are detected with a document id

Agent ids restart at `e1` on every new document, so after a navigation an old id can exist again
and point at a different element. `observe.js` now stores a random id on `window` once per
document and returns it as `PageObservation.document_id`. The executor compares it with the live
page before resolving any element: a mismatch is a `stale_observation` failure, so an old id
fails instead of hitting the wrong element. Within one document, a missing id is
`element_not_found`.

### Check before acting

Before acting, `target.js` reads the element's live state in one call: visible (same rule as
observation), enabled, text entry, read-only, checkable, select options, in a form, sensitive,
CAPTCHA. Failures are reported immediately with a reason instead of after Playwright's
actionability wait times out. Playwright still performs its own checks during the action.

### Which failures are data and which raise

- **Data** (`ActionResult.success=False`, `error.kind`): everything caused by the page's current
  state that the agent loop should react to by observing again, choosing another element, or
  handing over: `stale_observation`, `element_not_found`, `element_not_visible`,
  `element_disabled`, `element_not_editable`, `unsupported_element`, `option_not_found`,
  `invalid_action` (the browser rejected the input: unknown key, text in a number field),
  `sensitive_input_blocked`, `captcha_blocked`. Each kind has its own `ActionFailedError`
  subclass in `errors.py`; `raise_for_error()` raises it for callers that prefer exceptions.
- **Exceptions**: `ActionTimeoutError` (Playwright or the navigation the action started did not
  finish in time), `ActionNavigationError` (the action started a navigation that produced no
  document, e.g. `ERR_CONNECTION_REFUSED`) and `ActionExecutionError` (an unexpected Playwright
  error). This mirrors ADR 0001: a navigation to an HTTP 404 is still a successful action with
  `http_status=404`.

### Navigation tracking

While an action runs the executor listens for main-frame navigation requests, responses,
failures and `framenavigated`. After the Playwright call it lets one animation frame pass, waits
for a navigation that started to commit or fail, then for the `load` state. This covers
`requestSubmit()` and key presses, where Playwright does not wait for the navigation itself.
`ERR_ABORTED` (a navigation replaced by another) is not treated as a failure.

### Human hand-off

- Typing actions (`fill`, `select`, `press` on an element) into a field that is a password,
  has `autocomplete` `one-time-code`/`current-password`/`new-password`/`cc-*`, or was masked in
  the observation return `sensitive_input_blocked`, unless the executor was constructed with
  `allow_sensitive_input=True`. The flag belongs to whoever builds the executor, not to the
  model.
- Any action on an element that is, or is inside, a CAPTCHA widget, or that belongs to a form
  containing one, returns `captcha_blocked`. The check is per element, not per page, because the
  page-level CAPTCHA signal is deliberately loose (the word "captcha" in the text is enough).

### Verification reports facts

`ActionExecutor.perform()` observes again and `verify_action()` compares the two observations:
new document, URL/title/text changed, elements added or removed, values, checked and enabled
states that changed, the target's before/after state and whether it now holds the filled text,
selected option or expected checked state, scroll movement, new dialogs and page errors, plus one
plain sentence per change. Element-level differences are only computed within one document.
Masked values are never compared or echoed. Whether the change achieves the goal is left to the
goal-evaluation milestone.

## Consequences

- The agent loop can branch on `error.kind` without parsing messages and stop for a human on
  `human_intervention_required`.
- Observation writes one more property into the page (`window.__browserAgentDocumentId`).
- Limits: main frame only; popups and new tabs opened by an action are not followed; a
  navigation that a page starts later than one animation frame after the action (e.g. from a
  timer) is not waited for, and the next observation may fail or see the old page; elements
  hidden with `opacity: 0` (e.g. custom-styled checkboxes) count as not visible, as in
  observation.

## Addendum (2026-12-29): error pages and dialog text in the change report

The model reads the change report, not the `ActionResult`. Until now two facts stopped at the result: the
HTTP status of a loaded document, and what a dialog said. The report told the model that a dialog had
opened, but not its text, and left it to guess from the page that a link had led to an error page.

- A status of 400 or more adds a line that names the status and says that this is an error page. The step
  still succeeds: the click did what a click does, and an error page can hold what the goal needs. A
  connection that fails altogether still raises `ActionNavigationError` and makes the step a failed one.
- A dialog line quotes the message on one line, cut at 300 characters. The page wrote it, so it is untrusted
  text like the rest of the page, and quoting keeps it apart from the report's own words.
- Dialogs are still dismissed before the model sees them. It can react to what one said, but cannot accept a
  `confirm`.

The scenario `get-past-a-dead-link-and-a-dialog` needs both lines: its scripted solution raises when either is
missing. How a real model uses them is unmeasured.

## Addendum (2026-12-30): the start page

The start page is opened by the loop, not by an action, so it has no change report, and a run on a missing page
began as if nothing had happened. The loop now writes the same lines (HTTP error, dialogs, page errors) to
`AgentRun.start_notes`.

- They stand before the first step in every prompt, also when earlier steps are omitted: a dialog's text can
  matter late in a run, and nothing else in the context repeats it.
- An HTTP error is also added to `AgentRun.warnings`, because a wrong `--start-url` is usually the person's
  mistake. The run still goes on, for the reason above: an error page can lead to what the goal needs.
- `start_notes` is an optional field of `run.json`, so `format_version` stays 3. A crashed or interrupted run
  now keeps its warnings and start notes too; before, its trace dropped the warnings.
