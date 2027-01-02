# browser-agent

[![CI](https://github.com/erahy/browser-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/erahy/browser-agent/actions/workflows/ci.yml)

An autonomous browser agent built on [Playwright](https://playwright.dev/python/): it takes a goal in plain
language, drives a real Chromium browser one step at a time, and checks the result against the goal.

- **Nothing is assumed to have worked.** After every action the page is read again, and the model is told what
  changed, which HTTP error came back, what a dialog said, or that it is repeating itself.
- **"Done" is a claim, not a result.** A goal check written in advance decides whether the goal was met, and a
  claim that fails it goes back to the model, a limited number of times.
- **It stops where a person is needed.** At a sign-in form or a CAPTCHA the run ends, or asks you to deal with it
  in the window and then continues. It never types a password and never tries to get past a CAPTCHA.
- **Every run can be read afterwards.** A trace holds each decision, what it changed and a screenshot, and turns
  into one HTML report.

**Not yet proven:** no live language model has driven this agent. The demo and the tests use scripted decisions,
and the OpenAI-compatible provider has only met mocked and scripted servers. See [CHANGELOG.md](CHANGELOG.md) for
what works and what is unverified.

## Quick start

Needs Python 3.12 or newer, and no model server or key:

```powershell
git clone https://github.com/erahy/browser-agent
cd browser-agent
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]" -c constraints.txt
.venv\Scripts\python -m playwright install chromium
.venv\Scripts\python -m browser_agent.demo --trace-dir traces    # ten goals on a local demo shop
.venv\Scripts\python -m browser_agent trace (Get-ChildItem traces)[0].FullName    # one run as an HTML report
```

[Demo and traces](#demo-and-traces) shows the output and what goes wrong in it on purpose. From there:
[how the loop works and every way it ends](docs/architecture.md), [a goal of your own on a real
model](#using-a-real-model), [the runs that must stop](#runs-that-must-stop), or [what each part
does](docs/features.md).

## Setup

Requires Python 3.12+ (developed on 3.14, Windows 11; CI runs ruff, mypy and pytest, browser tests
included, on Ubuntu with 3.12 and 3.14).

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]" -c constraints.txt
.venv\Scripts\python -m playwright install chromium
```

`constraints.txt` pins the versions the checks last passed with, and CI installs the same ones. Without
`-c constraints.txt`, pip takes the newest versions that the ranges in `pyproject.toml` allow.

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

Output of a real run (2026-12-29, stdout; a test compares it with a new run, ports and trace folders aside; the loop also logs the three failed steps and the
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

The examples below read the demo site from `demo_site/`, so run them from the repository root.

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
docs/architecture.md   the loop as a diagram, how runs end, modules and what they use
docs/features.md       what each part does, in detail
docs/adr/              architecture decisions
```
