# Architecture

How one run goes from a goal to a checked result, every way it can end, and which module does each step. The
reasons behind the choices are in the [decision records](adr/), and [features.md](features.md) has the details.

## The loop

```mermaid
flowchart TD
    start["browser, observation<br/>open and read the start page"] -->|"cannot be opened"| browser_error(["browser_error"])
    start --> blocked{"CAPTCHA or<br/>sign-in form?"}
    blocked -->|"yes, and nobody to ask"| needs_human(["needs_human"])
    blocked -->|"no, or a person dealt with it"| limits{"A limit<br/>reached?"}
    limits -->|"failed steps in a row"| too_many_failures(["too_many_failures"])
    limits -->|"repeated steps in a row"| going_in_circles(["going_in_circles"])
    limits -->|"steps"| step_budget_exhausted(["step_budget_exhausted"])
    limits -->|"no"| decide["decision<br/>one decision from goal, history and page"]
    decide -->|"no answer from the model"| model_error(["model_error"])
    decide -->|"act"| act["actions<br/>perform, read the page again, compare"]
    decide -->|"finish"| check["evaluation<br/>compare the claim with the goal check"]
    decide -->|"ask_human"| needs_human
    act -->|"page cannot be read"| browser_error
    act -->|"CAPTCHA or sensitive field"| needs_human
    act --> record["agent<br/>record the step"]
    decide -->|"invalid answer"| record
    check -->|"not met, and a retry is left"| record
    check -->|"otherwise"| finished(["finished"])
    record --> blocked
```

- **One decision, one action.** The model never sends a list of clicks. It sees the page as it is now, and what
  its last action changed, before it decides again. A plan is a note the model keeps for itself; the loop does not
  execute it.
- **Ids instead of selectors.** An observation gives every interactive element an id. An id from an earlier page
  fails as stale instead of pointing at whatever took its place.
- **Most failures are steps.** A hidden element, a timeout, a failed navigation, an invalid answer or a rejected
  claim is recorded and shown to the model. Only the ends in the diagram stop a run.
- **The check for a person comes first.** It runs on the start page and after every step, before the limits and
  before the model is asked. So a run that reaches a sign-in on its last step still says that it needs a person.

## How a run ends

| Status | When | Who decides | Decisions |
| --- | --- | --- | --- |
| `finished` | The model says it is done, and the goal check does not send the claim back | model, then loop | [0003](adr/0003-decision-model-and-agent-loop.md), [0007](adr/0007-goal-verdict-recovery.md) |
| `needs_human` | A CAPTCHA or sign-in form, an action on a sensitive field, or the model asks for a person | loop or model | [0002](adr/0002-action-layer.md), [0011](adr/0011-login-wall-stop.md) |
| `step_budget_exhausted` | `BROWSER_AGENT_MAX_STEPS` steps without an answer | loop | [0003](adr/0003-decision-model-and-agent-loop.md) |
| `too_many_failures` | `BROWSER_AGENT_MAX_CONSECUTIVE_FAILURES` failed steps in a row | loop | [0003](adr/0003-decision-model-and-agent-loop.md) |
| `going_in_circles` | `BROWSER_AGENT_MAX_REPEATED_STEPS` steps in a row that did the same on the same page as before | loop | [0017](adr/0017-runs-in-circles.md) |
| `model_error` | The model server cannot be reached or does not answer in its protocol | loop | [0003](adr/0003-decision-model-and-agent-loop.md), [0006](adr/0006-openai-compatible-provider.md) |
| `browser_error` | The start page cannot be opened, or the page cannot be read any more | loop | [0003](adr/0003-decision-model-and-agent-loop.md) |

`finished` means only that the model said so. Whether the goal was met is the separate verdict of the goal check:
`met`, `not_met` or `unverifiable` ([ADR 0004](adr/0004-goal-verification.md)). A claim that is `not_met` goes back
to the model while `BROWSER_AGENT_MAX_GOAL_RETRIES` allows it. Without a check there is no verdict.

With a person at a visible window (`run --headed`), a CAPTCHA or sign-in form is handed to them and the same run
goes on afterwards. The agent itself never touches either.

## Modules

A test compares the "Uses" column with the imports in `src/browser_agent`, so it is the real dependency graph.

| Module | Does | Uses | Decisions |
| --- | --- | --- | --- |
| `config` | Settings from the environment, validated | nothing | |
| `errors` | The exception hierarchy | nothing | [0001](adr/0001-architecture-and-observation-model.md), [0002](adr/0002-action-layer.md) |
| `browser` | Session lifecycle, navigation, dialogs, new tabs | `config`, `errors` | [0001](adr/0001-architecture-and-observation-model.md), [0015](adr/0015-new-tabs.md) |
| `observation` | The page as text and elements with ids, secrets masked | `errors` | [0001](adr/0001-architecture-and-observation-model.md) |
| `actions` | Performs one action and reports what changed | `browser`, `errors`, `observation` | [0002](adr/0002-action-layer.md), [0008](adr/0008-wait-action-and-recovery-scenarios.md) |
| `evaluation` | Checks a claim against facts written in advance | `observation` | [0004](adr/0004-goal-verification.md), [0013](adr/0013-goal-checks-for-run.md) |
| `decision` | What the model is shown and may answer, scripted and HTTP models | `actions`, `config`, `errors`, `evaluation`, `observation` | [0003](adr/0003-decision-model-and-agent-loop.md), [0006](adr/0006-openai-compatible-provider.md), [0009](adr/0009-model-written-plans.md) |
| `agent` | The loop, its limits and the hand-off to a person | `actions`, `browser`, `decision`, `errors`, `evaluation`, `observation`, `tracing` | [0003](adr/0003-decision-model-and-agent-loop.md), [0007](adr/0007-goal-verdict-recovery.md), [0011](adr/0011-login-wall-stop.md), [0017](adr/0017-runs-in-circles.md) |
| `tracing` | `run.json`, screenshots and the HTML report | `actions`, `agent`, `config`, `decision`, `evaluation`, `observation` | [0005](adr/0005-run-traces.md), [0014](adr/0014-traces-of-unfinished-runs.md), [0016](adr/0016-trace-report.md) |
| `console` | Output helpers of the two commands | `decision` | |
| `cli` | The `run` and `trace` commands | `agent`, `browser`, `config`, `console`, `decision`, `errors`, `evaluation`, `tracing` | [0012](adr/0012-run-command.md) |
| `demo_server` | Serves the demo site on a local port | nothing | |
| `scenarios` | The demo's goals, goal checks and scripted solutions | `actions`, `agent`, `decision`, `evaluation` | [0008](adr/0008-wait-action-and-recovery-scenarios.md), [0010](adr/0010-changed-layout-scenario.md) |
| `demo` | Runs the scenarios and prints them | `agent`, `browser`, `config`, `console`, `decision`, `demo_server`, `errors`, `scenarios` | |

What the graph is meant to keep true:

- `agent` and `tracing` are the one pair that use each other. A trace is made of the loop's own models, so
  `tracing` imports `agent`; `agent` imports `tracing` only when a run is given a trace folder. Apart from that
  import there is no cycle.
- Only `browser`, `observation` and `actions` drive Playwright; `config` borrows one of its types for the viewport. The
  loop, the decisions, the goal checks and the traces work on plain data.
- The loop knows a model only as a `DecisionModel`. The scripted model of the demo and the HTTP client are
  interchangeable, and neither can touch the browser.
