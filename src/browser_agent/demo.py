"""Run every demo scenario with its scripted solution and write a trace for each run.

``python -m browser_agent.demo [--trace-dir traces]`` starts the local demo site, runs each
scenario in :mod:`browser_agent.scenarios` in headless Chromium and prints the goal, the number of
steps, the run status, the goal verdict and the trace folder. The decisions come from
:class:`ScriptedDecisionModel`, a deterministic replay, not a language model. The exit code is 0
when every goal check is met and 1 otherwise.
"""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

from browser_agent.agent.loop import AgentRun, BrowserAgent
from browser_agent.browser.session import BrowserSession
from browser_agent.config import BrowserSettings
from browser_agent.decision.scripted import ScriptedDecisionModel
from browser_agent.demo_server import DEFAULT_ROOT, DemoServer
from browser_agent.scenarios import SCENARIOS, Scenario

DEFAULT_TRACE_DIR = Path("traces")


async def run_scenarios(
    scenarios: Sequence[Scenario],
    *,
    server: DemoServer,
    trace_dir: Path,
    settings: BrowserSettings | None = None,
) -> list[AgentRun]:
    """Run each scenario's scripted solution in one browser session, traced under ``trace_dir``."""
    runs: list[AgentRun] = []
    async with BrowserSession(settings) as session:
        for scenario in scenarios:
            model = ScriptedDecisionModel(scenario.scripted_solution(), name="scripted")
            agent = BrowserAgent(session, model, trace_dir=trace_dir)
            runs.append(
                await agent.run(
                    scenario.goal,
                    start_url=server.url(scenario.start_path),
                    check=scenario.check,
                )
            )
    return runs


def format_run(position: str, scenario: Scenario, run: AgentRun) -> str:
    verdict = "none" if run.verdict is None else f"{run.verdict.status} ({run.verdict.reason})"
    lines = [
        f"{position} {scenario.name}",
        f"  goal:    {run.goal}",
        f"  steps:   {len(run.steps)}",
        f"  status:  {run.status}",
        f"  verdict: {verdict}",
    ]
    if run.answer is not None:
        lines.append(f"  answer:  {run.answer}")
    lines.append(f"  trace:   {run.trace_dir}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m browser_agent.demo",
        description="Run the demo scenarios with their scripted solutions (not an LLM).",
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
    parser.add_argument("--headed", action="store_true", help="show the browser window")
    args = parser.parse_args(argv)

    settings = BrowserSettings()
    if args.headed:
        settings = settings.model_copy(update={"headless": False})
    trace_dir: Path = args.trace_dir.resolve()
    try:
        server = DemoServer(args.site)
    except FileNotFoundError as error:
        parser.error(str(error))

    print(
        "Scripted demo: each scenario is solved by ScriptedDecisionModel, "
        "a fixed replay of steps, not an LLM.",
    )
    with server:
        print(f"Demo site: {server.base_url}/")
        print(f"Traces:    {trace_dir}")
        runs = asyncio.run(
            run_scenarios(SCENARIOS, server=server, trace_dir=trace_dir, settings=settings)
        )

    for number, (scenario, run) in enumerate(zip(SCENARIOS, runs, strict=True), start=1):
        print()
        print(format_run(f"[{number}/{len(SCENARIOS)}]", scenario, run))
    met = sum(run.goal_met for run in runs)
    print()
    print(f"{met} of {len(runs)} scenario goal checks met.")
    return 0 if met == len(runs) else 1


if __name__ == "__main__":
    sys.exit(main())
