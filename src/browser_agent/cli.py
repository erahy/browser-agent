"""Command line: ``python -m browser_agent run "<goal>" --start-url URL`` and ``trace FOLDER``.

``run`` works on one goal on one site with the model server set by ``BROWSER_AGENT_LLM_*`` and
prints how the run ended. The server is checked before a browser starts, so a wrong URL, key or
model name is one line on stderr.

Without an ``--expect-*`` option a finished run is only the model's claim, and the output says so.
With one or more, they form a :class:`GoalCheck`: a claim that fails it goes back to the model
(within ``BROWSER_AGENT_MAX_GOAL_RETRIES``) and the exit code is 0 only if the check is met.

``trace`` turns the trace folder of an earlier run into one HTML file. It needs neither a model
nor a browser.
"""

import argparse
import asyncio
import json
import logging
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final, TextIO
from urllib.parse import urlsplit

from pydantic import ValidationError

from browser_agent.agent.loop import AgentRun, BrowserAgent, HumanHelper
from browser_agent.browser.session import BrowserSession
from browser_agent.config import BrowserSettings, LLMSettings
from browser_agent.console import (
    SERVER_HINT,
    TerminalHelper,
    describe_plan,
    describe_settings_error,
    tolerate_unencodable_output,
)
from browser_agent.decision.models import ActDecision, HumanHandoff, StepRecord
from browser_agent.decision.openai_compat import OpenAICompatDecisionModel
from browser_agent.errors import BrowserLaunchError, DecisionProviderError
from browser_agent.evaluation import GoalCheck, GoalVerdict
from browser_agent.tracing import RUN_FILE, write_report

EXIT_FINISHED: Final = 0
"""The goal check was met, or without one the model reported the goal as achieved (its claim)."""
EXIT_NOT_FINISHED: Final = 1
"""The run ended any other way: the goal check was not met or could not be checked, a human is
needed, a limit was hit, the model or page failed."""
EXIT_NOT_STARTED: Final = 2
"""Nothing ran: bad arguments or settings, no usable model server, or no browser."""
EXIT_INTERRUPTED: Final = 130
"""Stopped with Ctrl+C; 128 + SIGINT, as shells report it. A trace is still written."""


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


def url_pattern(value: str) -> str:
    """Argument type: a regular expression that is not blank."""
    try:
        re.compile(value)
    except re.error as error:
        raise argparse.ArgumentTypeError(f"not a valid regular expression: {error}") from error
    if not value.strip():
        raise argparse.ArgumentTypeError("must not be empty")
    return value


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
            "codes: 0 the model reported the goal as achieved and every --expect-* option held "
            "(without one the claim is not verified), 1 the run ended any other way, 2 nothing "
            "was run (arguments, settings, model server, browser), 130 interrupted with Ctrl+C."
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
    expect = run.add_argument_group(
        "goal check",
        "Facts that must hold when the model says it is done. They are not shown to the model; a "
        "claim that fails one is sent back to it, up to BROWSER_AGENT_MAX_GOAL_RETRIES times.",
    )
    expect.add_argument(
        "--expect-url",
        type=url_pattern,
        metavar="REGEX",
        help="regular expression to find in the URL of the final page",
    )
    expect.add_argument(
        "--expect-text",
        type=goal_text,
        action="append",
        default=[],
        metavar="TEXT",
        help="text the final page must show, ignoring case and spacing (repeatable)",
    )
    expect.add_argument(
        "--expect-answer",
        type=goal_text,
        action="append",
        default=[],
        metavar="TEXT",
        help="text the model's answer must contain, ignoring case and spacing (repeatable)",
    )
    run.add_argument(
        "--headed",
        action="store_true",
        help="show the browser window; at a CAPTCHA or a sign-in, ask the person at this "
        "terminal to deal with it there and continue the run",
    )
    run.add_argument("-v", "--verbose", action="store_true", help="log every step to stderr")
    trace = commands.add_parser(
        "trace",
        help="Write a readable report of a traced run.",
        description=(
            "Writes report.html next to the run.json in FOLDER: every step with its decision, "
            "result and screenshot in one file that loads nothing else. Prints its path. Exit "
            "codes: 0 written, 2 FOLDER holds no readable trace or cannot be written."
        ),
    )
    trace.add_argument(
        "folder", type=Path, metavar="FOLDER", help="trace folder of one run (holds run.json)"
    )
    return parser


def goal_check(args: argparse.Namespace) -> GoalCheck | None:
    """The check made of the ``--expect-*`` options; None when none was given."""
    if not (args.expect_url or args.expect_text or args.expect_answer):
        return None
    return GoalCheck(
        url_pattern=args.expect_url,
        page_text=tuple(args.expect_text),
        answer_text=tuple(args.expect_answer),
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    tolerate_unencodable_output()
    if args.command == "trace":
        return _report(args.folder)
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
    human = human_helper(headed=args.headed, stdin=sys.stdin)

    try:
        run = asyncio.run(
            _check_and_run(
                args.goal, args.start_url, goal_check(args), model, settings, trace_dir, human
            )
        )
    except DecisionProviderError as error:
        return _refuse(f"model server not usable: {error}\n{SERVER_HINT}")
    except BrowserLaunchError as error:
        return _refuse(f"{error}\nInstall it with `python -m playwright install chromium`.")
    except KeyboardInterrupt:
        print("interrupted: the run was stopped before it ended", file=sys.stderr)
        return EXIT_INTERRUPTED
    print(format_outcome(run))
    achieved = run.succeeded if run.verdict is None else run.goal_met
    return EXIT_FINISHED if achieved else EXIT_NOT_FINISHED


def human_helper(*, headed: bool, stdin: TextIO) -> HumanHelper | None:
    """Hand a CAPTCHA or a sign-in to a person only if they can see the window and answer."""
    return TerminalHelper() if headed and stdin.isatty() else None


def _report(folder: Path) -> int:
    try:
        print(write_report(folder))
    except OSError as error:
        return _refuse(f"cannot read or write the trace: {error}")
    except ValidationError as error:
        return _refuse(
            f"{folder / RUN_FILE} is not a run trace: {error.error_count()} invalid value(s)"
        )
    return EXIT_FINISHED


def _refuse(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return EXIT_NOT_STARTED


async def _check_and_run(
    goal: str,
    url: str,
    check: GoalCheck | None,
    model: OpenAICompatDecisionModel,
    settings: BrowserSettings,
    trace_dir: Path | None,
    human: HumanHelper | None = None,
) -> AgentRun:
    """Raises :class:`DecisionProviderError` only from the check; the loop records later ones."""
    async with model:
        await model.check_server()
        print(f"Model: {model.name} at {model.base_url}", flush=True)
        async with BrowserSession(settings) as session:
            agent = BrowserAgent(session, model, trace_dir=trace_dir, human=human)
            return await agent.run(goal, start_url=url, check=check)


def describe_step(step: StepRecord) -> str:
    """One line per step. Text the model typed is left out: it may be something sensitive."""
    if step.decision is None:
        what = "invalid answer"
    elif isinstance(step.decision, ActDecision):
        what = f"{step.decision.action.kind}: {step.decision.reason}"
    else:
        what = step.decision.kind
    return f"{step.index}. {what}" + (f" [failed: {step.error}]" if step.failed else "")


def describe_handoff(handoff: HumanHandoff) -> str:
    when = "at the start" if handoff.after_step == 0 else f"after step {handoff.after_step}"
    outcome = {
        "resumed": f"done, continued on {handoff.resumed_url}",
        "still_blocked": "done, but the page still needed a person",
        "stopped": "the person ended the run",
    }[handoff.outcome]
    return f"Handed to a person {when} ({handoff.url}): {outcome}"


def describe_verdict(verdict: GoalVerdict) -> list[str]:
    return [
        f"Check:  {verdict.status} ({verdict.reason})",
        *(f"  {c.status}: {c.criterion} ({c.detail})" for c in verdict.criteria),
    ]


def format_outcome(run: AgentRun) -> str:
    lines = [f"Goal:   {run.goal}", f"Status: {run.status} ({run.reason})"]
    if run.final_url is not None:
        lines.append(f"Page:   {run.final_url}")
    if run.plan is not None:
        lines.append(f"Plan:   {describe_plan(run.plan)}")
    lines.append(f"Steps:  {len(run.steps)}")
    lines += [f"  {describe_step(step)}" for step in run.steps]
    lines += [describe_handoff(handoff) for handoff in run.handoffs]
    if run.answer is not None:
        lines.append(f"Answer: {run.answer}")
    if run.data:
        lines.append(f"Data:   {json.dumps(run.data, ensure_ascii=False)}")
    if run.trace_dir is not None:
        lines.append(f"Trace:  {run.trace_dir}")
    if run.verdict is not None:
        lines += describe_verdict(run.verdict)
    elif run.succeeded:
        lines.append("Not verified: this is the model's claim; no goal check was given.")
    lines += [f"Warning: {warning}" for warning in run.warnings]
    return "\n".join(lines)
