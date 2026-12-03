# ADR 0001: Architecture and page observation model

- Status: accepted
- Date: 2026-12-03

## Context

The agent will turn a natural-language goal into a loop of observe, choose an action, act,
verify and recover. Day 1 builds the parts every later step depends on: a browser session
with a predictable lifecycle, a structured view of the page, and a local site to test against.

## Decisions

### Module boundaries

- `browser_agent.config`: `BrowserSettings` (pydantic-settings, `BROWSER_AGENT_*`). The only
  place runtime knobs are read.
- `browser_agent.browser`: `BrowserSession` owns Playwright, the Chromium browser, one
  context and one page. It navigates, takes screenshots and records events. It knows nothing
  about observation or planning.
- `browser_agent.observation`: `observe_page(page)` turns a Playwright `Page` into a
  `PageObservation`. It depends on Playwright's `Page` only, not on the session.
- `browser_agent.errors`: one exception hierarchy rooted at `BrowserAgentError`.
- `browser_agent.demo_server`: static server for `demo_site/`.

### Navigation results and errors

A navigation that yields a document returns a `NavigationResult`, including 4xx/5xx responses:
an error page is still a page the agent can observe and reason about, so the status is data
(`status`, `is_http_error`) instead of an exception. Navigations that yield no document raise:
`NavigationTimeoutError` when the load state is not reached in time, `NavigationFailedError`
(with the Chromium `net::ERR_*` code when there is one) for refused connections, DNS failures,
invalid URLs and aborts.

### Dialogs and page errors

A JavaScript dialog with no handler blocks the page. The session registers a context-wide
handler that dismisses `alert`/`confirm`/`prompt` (the safe answer: a dismissed confirm does
not delete or submit anything) and accepts `beforeunload` so the agent's own navigations are
not blocked. Each dialog is recorded as a `DialogEvent`. Uncaught page exceptions are recorded
as `PageErrorEvent`. Later steps decide what to do with these events; the session never hangs.

### Element ids: stamping `data-agent-id` instead of handing out selectors

The model needs a short, unambiguous handle for "the thing to click". Options considered:

1. Raw CSS/XPath selectors generated per observation. They are long, cost tokens, are often
   ambiguous (several matches) and break when classes or structure shift between the
   observation and the action.
2. Playwright role/name locators. Readable, but not unique (two "Add to cart" buttons) and the
   model would have to copy names exactly.
3. Index into the observation list. Short, but an index means nothing once the DOM changes.
4. **Stamp an id on the element itself.** Chosen.

The observation script stamps `data-agent-id="e<n>"` on every interactive element in the main
frame, in document order, and reports it. Actions target `[data-agent-id="e<n>"]`
(`agent_selector()`), which matches exactly one element or none. Properties:

- Stable: an element keeps its id across observations of the same document; a counter on
  `window` means ids are never reused, so a stale id can fail but cannot silently hit a
  different element.
- Hidden and over-limit elements are stamped too, so an element that appears later keeps the
  id it was given first.
- Duplicates created by the page (e.g. `cloneNode`) are renumbered; the first element in
  document order keeps the original.
- A new document (navigation, reload) starts numbering again. Ids are only meaningful together
  with the observation they came from.

The trade-off is that observation writes attributes into the page DOM. A page script that
inspects attributes could notice; in practice this is harmless, and it is the same technique
accessibility and testing tools use.

The observation also bounds its output (`max_elements`, `max_text_chars`, visible elements only
by default) and reports whether it truncated, so the prompt size stays predictable. Values of
password fields and fields marked as one-time codes or card data are masked inside the page, so
the raw value never reaches Python, logs or a model.

Limits today: the main frame only (no iframes or shadow DOM), and the accessible name is a
practical approximation, not the full accname algorithm.

### Local demo site

Tests and demos run against `demo_site/`, a small static laptop shop served by the stdlib
`http.server` on an ephemeral `127.0.0.1` port in a background thread. Third-party sites change
layout, rate-limit, show consent banners and CAPTCHAs, and make tests slow and flaky. A local
site is deterministic, works offline, and lets us create the hard cases on purpose (dialogs,
login walls, CAPTCHA markers, disabled and hidden controls). It contains no real third-party
scripts.

### Safety stance on CAPTCHAs, logins and access controls

The agent never tries to solve or bypass a CAPTCHA, guess or brute-force credentials, or get
around paywalls or other access controls. Observation only *detects* them:

- `signals.has_password_field` / `likely_login_wall`: a visible password input.
- `signals.likely_captcha` with `captcha_markers`: reCAPTCHA/hCaptcha/Turnstile iframes,
  scripts or widget classes, `data-sitekey`, captcha-named elements, or the word "captcha" in
  the page text.

Detection errs on the side of false positives, because the response to a signal is to pause
and ask a human, which is cheap. The loop that acts on these signals is not built yet.

## Consequences

- The action layer (next step) can target elements by id and verify results by observing again.
- Ids reset on navigation, so the agent must observe after every navigation before acting.
- Iframe and shadow DOM content is invisible to the agent until observation is extended.
