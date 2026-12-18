"""Command line: ``python -m browser_agent run "<goal>" --start-url URL``.

Runs one goal on one site with the model server set by ``BROWSER_AGENT_LLM_*`` and prints how the
run ended. The server is checked before a browser starts, so a wrong URL, key or model name is one
line on stderr. There is no goal check for a free-form goal: a finished run is the model's claim,
and the output says so.
"""

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit

from pydantic import ValidationError

from browser_agent.agent.loop import AgentRun, BrowserAgent
from browser_agent.browser.session import BrowserSession
from browser_agent.config import BrowserSettings, LLMSettings
from browser_agent.console import (
    SERVER_HINT,
    describe_plan,
    describe_settings_error,
    tolerate_unencodable_output,
)
from browser_agent.decision.models import ActDecision, StepRecord
from browser_agent.decision.openai_compat import OpenAICompatDecisionModel
from browser_agent.errors import BrowserLaunchError, DecisionProviderError

EXIT_FINISHED: Final = 0
"""The model reported the goal as achieved (its claim; nothing verified it)."""
EXIT_NOT_FINISHED: Final = 1
"""The run ended any other way: a human is needed, a limit was hit, the model or page failed."""
EXIT_NOT_STARTED: Final = 2
"""Nothing ran: bad arguments or settings, no usable model server, or no browser."""


def start_url(value: str) -> str:
    """Argument type: an http(s) URL with a host and without credentials."""
    try:
        parts = urlsplit(value)
        host = parts.hostname
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"not a valid URL: {error}") from error
    if parts.scheme not in ("http", "https") or not host:
        raise argparse.ArgumentTypeError("must be a full http:// or https:// URL")
    if parts.username is not None or parts.password is not None:
        # They would end up in the trace and the model's prompt, and the agent never signs in.
        raise argparse.ArgumentTypeError("must not contain a user name or password")
    return value


def goal_text(value: str) -> str:
    """Argument type: text that is not blank."""
    if not value.strip():
        raise argparse.ArgumentTypeError("must not be empty")
    return value.strip()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m browser_agent", description="Autonomous browser agent on Playwright."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser(
        "run",
        help="Work on a goal in a real browser with the configured model.",
        description=(
            "Opens URL in Chromium and lets the OpenAI-compatible model server set by "
            "BROWSER_AGENT_LLM_* work on GOAL. The run stops at CAPTCHAs and login forms. Exit "
            "codes: 0 the model reported the goal as achieved (not verified), 1 the run ended "
            "any other way, 2 nothing was run (arguments, settings, model server, browser)."
        ),
    )
    run.add_argument("goal", type=goal_text, help="What to achieve, in plain language.")
    run.add_argument(
        "--start-url", type=start_url, required=True, metavar="URL", help="page to start on"
    )
    run.add_argument(
        "--trace-dir",
        type=Path,
        metavar="DIR",
        help="also write run.json and a screenshot per step to a new folder under DIR",
    )
    run.add_argument("--headed", action="store_true", help="show the browser window")
    run.add_argument("-v", "--verbose", action="store_true", help="log every step to stderr")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    tolerate_unencodable_output()
    logging.basicConfig(format="%(levelname)s: %(message)s")
    if args.verbose:
        logging.getLogger("browser_agent").setLevel(logging.INFO)

    trace_dir: Path | None = args.trace_dir
    try:
        settings = BrowserSettings()
        model = OpenAICompatDecisionModel.from_settings(LLMSettings())
        if trace_dir is not None:
            trace_dir = trace_dir.resolve()
            trace_dir.mkdir(parents=True, exist_ok=True)
    except ValidationError as error:
        return _refuse(f"invalid BROWSER_AGENT_* settings: {describe_settings_error(error)}")
    except DecisionProviderError as error:
        return _refuse(str(error))
    except OSError as error:
        return _refuse(f"cannot use --trace-dir: {error}")
    if args.headed:
        settings = settings.model_copy(update={"headless": False})

    try:
        run = asyncio.run(_check_and_run(args.goal, args.start_url, model, settings, trace_dir))
    except DecisionProviderError as error:
        return _refuse(f"model server not usable: {error}\n{SERVER_HINT}")
    except BrowserLaunchError as error:
        return _refuse(f"{error}\nInstall it with `python -m playwright install chromium`.")
    print(format_outcome(run))
    return EXIT_FINISHED if run.succeeded else EXIT_NOT_FINISHED


def _refuse(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return EXIT_NOT_STARTED


async def _check_and_run(
    goal: str,
    url: str,
    model: OpenAICompatDecisionModel,
    settings: BrowserSettings,
    trace_dir: Path | None,
) -> AgentRun:
    """Raises :class:`DecisionProviderError` only from the check; the loop records later ones."""
    async with model:
        await model.check_server()
        print(f"Model: {model.name} at {model.base_url}", flush=True)
        async with BrowserSession(settings) as session:
            return await BrowserAgent(session, model, trace_dir=trace_dir).run(goal, start_url=url)


def describe_step(step: StepRecord) -> str:
    """One line per step. Text the model typed is left out: it may be something sensitive."""
    if step.decision is None:
        what = "invalid answer"
    elif isinstance(step.decision, ActDecision):
        what = f"{step.decision.action.kind}: {step.decision.reason}"
    else:
        what = step.decision.kind
    return f"{step.index}. {what}" + (f" [failed: {step.error}]" if step.failed else "")


def format_outcome(run: AgentRun) -> str:
    lines = [f"Goal:   {run.goal}", f"Status: {run.status} ({run.reason})"]
    if run.final_url is not None:
        lines.append(f"Page:   {run.final_url}")
    if run.plan is not None:
        lines.append(f"Plan:   {describe_plan(run.plan)}")
    lines.append(f"Steps:  {len(run.steps)}")
    lines += [f"  {describe_step(step)}" for step in run.steps]
    if run.answer is not None:
        lines.append(f"Answer: {run.answer}")
    if run.data:
        lines.append(f"Data:   {json.dumps(run.data, ensure_ascii=False)}")
    if run.trace_dir is not None:
        lines.append(f"Trace:  {run.trace_dir}")
    if run.succeeded:
        lines.append("Not verified: this is the model's claim; no goal check was given.")
    return "\n".join(lines)
