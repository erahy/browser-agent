"""Run every demo scenario and write a trace for each run.

``python -m browser_agent.demo [--trace-dir traces] [--model scripted|openai_compat]`` starts the
local demo site, runs each scenario in :mod:`browser_agent.scenarios` in headless Chromium and
prints the goal, the number of steps, the run status, the steps that failed or only repeated an
earlier one, HTTP error pages and dialogs the run met, any finish claim the goal check rejected
(with the criteria that failed), the final goal verdict and the trace folder.

By default the decisions come from :class:`ScriptedDecisionModel`, a deterministic replay, not a
language model. With ``--model openai_compat`` they come from an OpenAI-compatible server
configured with ``BROWSER_AGENT_LLM_*`` (a local Ollama by default); the server is checked once
before any browser starts.

``--stops`` runs :data:`~browser_agent.scenarios.STOP_SCENARIOS` instead: runs that the loop must
end before their goal is met (a sign-in, a script that repeats itself). Each is checked against the
status it should end with. They need the scripted decisions, since a model that behaves well may
never run into the stop.

The exit code is 0 when every goal check is met (with ``--stops``: when every run stopped as
expected), 1 otherwise, and 2 when the model server is not configured or cannot be reached.
"""

import argparse
import asyncio
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from pydantic import ValidationError

from browser_agent.agent.loop import AgentRun, BrowserAgent
from browser_agent.browser.session import BrowserSession
from browser_agent.config import BrowserSettings, LLMSettings
from browser_agent.console import SERVER_HINT, describe_plan, tolerate_unencodable_output
from browser_agent.decision.base import DecisionModel
from browser_agent.decision.models import FinishDecision
from browser_agent.decision.openai_compat import OpenAICompatDecisionModel
from browser_agent.decision.scripted import ScriptedDecisionModel
from browser_agent.demo_server import DEFAULT_ROOT, DemoServer
from browser_agent.errors import DecisionProviderError
from browser_agent.scenarios import SCENARIOS, STOP_SCENARIOS, Scenario

DEFAULT_TRACE_DIR = Path("traces")
MODEL_CHOICES = ("scripted", "openai_compat")

type ModelFactory = Callable[[Scenario], DecisionModel]


def scripted_model(scenario: Scenario) -> DecisionModel:
    return ScriptedDecisionModel(scenario.scripted_solution(), name="scripted")


async def run_scenarios(
    scenarios: Sequence[Scenario],
    *,
    server: DemoServer,
    trace_dir: Path,
    settings: BrowserSettings | None = None,
    model_for: ModelFactory = scripted_model,
) -> list[AgentRun]:
    """Run each scenario in one browser session, traced under ``trace_dir``.

    ``model_for`` gives the decision model for a scenario; by default its scripted solution.
    """
    runs: list[AgentRun] = []
    async with BrowserSession(settings) as session:
        for scenario in scenarios:
            agent = BrowserAgent(session, model_for(scenario), trace_dir=trace_dir)
            runs.append(
                await agent.run(
                    scenario.goal,
                    start_url=server.url(scenario.start_path),
                    check=scenario.check,
                )
            )
    return runs


async def run_scenarios_with_provider(
    provider: OpenAICompatDecisionModel,
    scenarios: Sequence[Scenario],
    *,
    server: DemoServer,
    trace_dir: Path,
    settings: BrowserSettings | None = None,
) -> list[AgentRun]:
    """Check the model server once, then run every scenario with ``provider``; close it after.

    Raises:
        DecisionProviderError: the server cannot be reached, refuses the key or lacks the model.
    """
    async with provider:
        await provider.check_server()
        return await run_scenarios(
            scenarios,
            server=server,
            trace_dir=trace_dir,
            settings=settings,
            model_for=lambda _scenario: provider,
        )


def format_run(position: str, scenario: Scenario, run: AgentRun) -> str:
    verdict = "none" if run.verdict is None else f"{run.verdict.status} ({run.verdict.reason})"
    lines = [
        f"{position} {scenario.name}",
        f"  goal:    {run.goal}",
        f"  steps:   {len(run.steps)}",
        f"  status:  {run.status}",
    ]
    if scenario.expected_status != "finished":
        as_expected = "as expected" if scenario.ended_as_expected(run) else "NOT as expected"
        lines += [
            f"  stopped: {as_expected} ({scenario.expected_status})",
            f"  reason:  {run.reason}",
        ]
    if run.plan is not None:
        lines.append(f"  plan:    {describe_plan(run.plan)}")
    lines += [
        f"  failed step {step.index}: {step.error}"
        for step in run.steps
        if step.failed and not step.rejected_finish
    ]
    lines += [
        f"  repeated step {step.index}: same action on the same page as step {step.repeat_of}"
        for step in run.steps
        if step.repeat_of is not None
    ]
    for step in run.steps:
        if step.result is None:
            continue
        status = step.result.http_status
        if status is not None and status >= 400:
            lines.append(f"  HTTP error at step {step.index}: {status}")
        lines += [
            f"  dialog at step {step.index} ({dialog.dialog_type}, {dialog.response}): "
            + " ".join(dialog.message.split())
            for dialog in step.result.dialogs
        ]
    for step in run.rejected_finishes:
        claim = step.decision.answer if isinstance(step.decision, FinishDecision) else ""
        lines.append(f"  rejected claim at step {step.index}: {claim}")
        if step.goal_check is not None:
            lines += [
                f"    failed: {c.criterion} ({c.detail})"
                for c in step.goal_check.criteria
                if c.status != "passed"
            ]
    lines.append(f"  verdict: {verdict}")
    if run.answer is not None:
        lines.append(f"  answer:  {run.answer}")
    lines.append(f"  trace:   {run.trace_dir}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m browser_agent.demo",
        description="Run the demo scenarios with their scripted solutions (not an LLM) or with "
        "an OpenAI-compatible model server.",
    )
    parser.add_argument(
        "--model",
        choices=MODEL_CHOICES,
        default="scripted",
        help="who decides: the scenarios' scripted solutions (default) or an OpenAI-compatible "
        "server set with BROWSER_AGENT_LLM_* (default http://localhost:11434/v1, Ollama)",
    )
    parser.add_argument(
        "--trace-dir",
        type=Path,
        default=DEFAULT_TRACE_DIR,
        help=f"folder for run traces (default: {DEFAULT_TRACE_DIR})",
    )
    parser.add_argument(
        "--site", type=Path, default=DEFAULT_ROOT, help="demo site folder (default: demo_site)"
    )
    parser.add_argument(
        "--stops",
        action="store_true",
        help="run the scenarios that must end in a stop (login wall, going in circles) instead; "
        "scripted decisions only",
    )
    parser.add_argument("--headed", action="store_true", help="show the browser window")
    args = parser.parse_args(argv)
    if args.stops and args.model != "scripted":
        parser.error("--stops needs the scripted decisions (--model scripted)")
    scenarios = STOP_SCENARIOS if args.stops else SCENARIOS
    tolerate_unencodable_output()

    settings = BrowserSettings()
    if args.headed:
        settings = settings.model_copy(update={"headless": False})
    trace_dir: Path = args.trace_dir.resolve()
    try:
        server = DemoServer(args.site)
    except FileNotFoundError as error:
        parser.error(str(error))

    provider: OpenAICompatDecisionModel | None = None
    if args.model == "openai_compat":
        try:
            provider = OpenAICompatDecisionModel.from_settings(LLMSettings())
        except (DecisionProviderError, ValidationError) as error:
            print(f"error: model server settings: {error}", file=sys.stderr)
            return 2
        print(
            f"Model demo: decisions come from {provider.name} at {provider.base_url} "
            "(OpenAI-compatible server). Results depend on the model.",
        )
    else:
        print(
            "Scripted demo: each scenario is "
            + ("driven into its stop" if args.stops else "solved")
            + " by ScriptedDecisionModel, a fixed replay of steps, not an LLM.",
        )
    with server:
        print(f"Demo site: {server.base_url}/")
        print(f"Traces:    {trace_dir}")
        if provider is None:
            runs = asyncio.run(
                run_scenarios(scenarios, server=server, trace_dir=trace_dir, settings=settings)
            )
        else:
            try:
                runs = asyncio.run(
                    run_scenarios_with_provider(
                        provider, scenarios, server=server, trace_dir=trace_dir, settings=settings
                    )
                )
            except DecisionProviderError as error:
                print(f"error: model server not usable: {error}", file=sys.stderr)
                print(SERVER_HINT, file=sys.stderr)
                return 2

    for number, (scenario, run) in enumerate(zip(scenarios, runs, strict=True), start=1):
        print()
        print(format_run(f"[{number}/{len(scenarios)}]", scenario, run))
    right = sum(
        scenario.ended_as_expected(run) for scenario, run in zip(scenarios, runs, strict=True)
    )
    outcome = "runs stopped as expected" if args.stops else "scenario goal checks met"
    print()
    print(f"{right} of {len(runs)} {outcome}.")
    return 0 if right == len(runs) else 1


if __name__ == "__main__":
    sys.exit(main())
