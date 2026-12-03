# browser-agent

An autonomous browser agent built on Playwright (Python). The goal is to take a natural-language
task, plan it, and drive a real browser through observe → act → verify → recover until the task
is done, pausing for a human at logins, CAPTCHAs and other access controls.

This repository is at day 1: the browser layer and page observation exist; the agent does not.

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
  flag a likely login wall (visible password field) and a likely CAPTCHA (detection only).
- **Demo site** (`demo_site/`): a small static laptop shop: catalog, six detail pages, a working
  client-side search form, a sign-in page, a page that opens an alert on load (and a confirm on
  click), and a page with a CAPTCHA marker. `browser_agent.demo_server.DemoServer` serves it on
  an ephemeral `127.0.0.1` port from a background thread.

Design notes: [docs/adr/0001-architecture-and-observation-model.md](docs/adr/0001-architecture-and-observation-model.md).

## Planned (not built yet)

- Action layer: click, type, select, scroll, submit, targeting `data-agent-id`, with
  post-action verification.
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

from browser_agent.browser import BrowserSession
from browser_agent.demo_server import DemoServer
from browser_agent.observation import observe_page


async def main() -> None:
    with DemoServer() as server:
        async with BrowserSession() as session:
            result = await session.navigate(server.url("index.html"))
            observation = await observe_page(session.page)
            print(result.status, observation.title)
            for element in observation.elements[:5]:
                print(element.agent_id, element.role, element.name)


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
demo_site/             static demo shop
tests/unit/            no browser
tests/integration/     real headless Chromium (marker: browser)
docs/adr/              architecture decisions
```
