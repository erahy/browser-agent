# browser-agent

An autonomous browser agent built on Playwright (Python). The goal is to take a natural-language
task, plan it, and drive a real browser through observe → act → verify → recover until the task
is done, pausing for a human at logins, CAPTCHAs and other access controls.

The browser layer, page observation and the action layer exist; the planning agent loop does
not yet.

## What exists today

- **Configuration** (`browser_agent.config.BrowserSettings`): headless mode, viewport, navigation
  and action timeouts, artifacts directory. Read from `BROWSER_AGENT_*` environment variables or
  a `.env` file, validated by pydantic-settings. See `.env.example`.
- **Browser session** (`browser_agent.browser.BrowserSession`): async context manager that
  launches Chromium with one context and page, applies the viewport and default timeouts, and
  always closes, even when the body raises.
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
  `submit`, `press`, `navigate` and `go_back`. `parse_action(dict)` validates model output.
  - `ActionExecutor(session).execute(action, observation)` resolves `[data-agent-id="eN"]` in
    the live page, checks the element first, acts with the configured action timeout and
    returns an `ActionResult`: success or a typed failure, URL before/after, whether the main
    frame navigated, the HTTP status of a loaded document, dialogs and page errors raised
    during the action, scroll offsets, duration.
  - Failures the agent can react to are data (`result.error.kind`): `stale_observation` (the
    page shows a newer document than the observation), `element_not_found`,
    `element_not_visible`, `element_disabled`, `element_not_editable`, `unsupported_element`,
    `option_not_found`, `invalid_action`, and two human hand-offs: `sensitive_input_blocked`
    and `captcha_blocked`. `result.raise_for_error()` raises the matching typed error.
    Timeouts (`ActionTimeoutError`) and navigations that produce no document
    (`ActionNavigationError`) raise.
  - The executor never types into password, one-time-code or card fields unless it was built
    with `allow_sensitive_input=True`, and never acts on a CAPTCHA element or a form that
    contains one.
  - `executor.perform(action, observation)` also observes the page again and returns an
    `ActionOutcome` with an `ActionVerification`: URL/title/text changed, new document,
    elements added/removed, values, checked and enabled states that changed, whether the
    target now holds the filled text, selected option or checked state, scroll movement, new
    dialogs. It states facts; judging the goal is a later step.
- **Demo site** (`demo_site/`): a small static laptop shop: catalog, six detail pages, a working
  client-side search form, a sign-in page, a page that opens an alert on load (and a confirm on
  click), and a page with a CAPTCHA marker. `browser_agent.demo_server.DemoServer` serves it on
  an ephemeral `127.0.0.1` port from a background thread.

Design notes: [docs/adr/0001-architecture-and-observation-model.md](docs/adr/0001-architecture-and-observation-model.md),
[docs/adr/0002-action-layer.md](docs/adr/0002-action-layer.md).

## Planned (not built yet)

- Agent loop: goal → plan → observe → choose action → act → verify → retry/recover → confirm
  completion against the goal.
- Pluggable LLM providers.
- Human hand-off when a login wall, CAPTCHA or other access control is detected. The agent will
  never try to bypass them.
- Action history, traces, structured final results.
- More demo-site scenarios (changed layouts, slow pages, multi-step forms).

## Setup

Requires Python 3.12+ (developed on 3.14, Windows 11).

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
```

Tests marked `browser` launch headless Chromium against the local demo server only; no test
visits an external website.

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

## Layout

```
src/browser_agent/
  config.py            settings
  errors.py            exception hierarchy
  demo_server.py       local server for demo_site/
  browser/             session lifecycle, navigation results, events
  observation/         observe.js (runs in the page), models, observe_page()
  actions/             action models, ActionExecutor, target.js (runs in the page), verify
demo_site/             static demo shop
tests/unit/            no browser
tests/integration/     real headless Chromium (marker: browser)
docs/adr/              architecture decisions
```
