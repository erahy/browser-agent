"""Console output shared by the command-line entry points (``run`` and the demo)."""

import asyncio
import contextlib
import io
import sys
import threading
from collections.abc import Callable
from typing import TextIO

from pydantic import ValidationError

from browser_agent.decision.plan import Plan

SERVER_HINT = (
    "Start the server (for Ollama: `ollama serve` and `ollama pull <model>`) or "
    "set BROWSER_AGENT_LLM_BASE_URL / BROWSER_AGENT_LLM_MODEL."
)


def tolerate_unencodable_output() -> None:
    """Print an escape sequence for characters the console or pipe encoding lacks.

    Model answers can hold any character; failing on one after the run is done would lose it.
    """
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")


def describe_plan(plan: Plan) -> str:
    """One line: how long the plan is, when it was made or revised, and where it ended."""
    origin = "made" if plan.revision == 1 else f"revision {plan.revision}, made"
    return f"{len(plan.steps)} steps ({origin} at step {plan.set_at_step}), last on {plan.current}"


def describe_settings_error(error: ValidationError) -> str:
    """The invalid settings and why, without repeating their values (one could be a key)."""
    return "; ".join(
        f"{'.'.join(str(part) for part in issue['loc']) or 'settings'}: {issue['msg']}"
        for issue in error.errors()
    )


STOP_ANSWERS = frozenset({"stop", "s", "q", "quit"})


class TerminalHelper:
    """A :class:`~browser_agent.agent.HumanHelper` that asks the person at the terminal.

    Use it only with a visible browser window: the person deals with the CAPTCHA or the sign-in
    there, then presses Enter. ``stop`` (or the end of input) ends the run instead. Input is read
    on a daemon thread, so Ctrl+C while waiting stops the run at once.
    """

    def __init__(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        self._stdin = stdin
        self._stdout = stdout

    async def __call__(self, reason: str, url: str) -> bool:
        out = self._stdout or sys.stderr
        print(
            f"\nNeeds you: {reason}.\n"
            "Deal with it in the browser window; the agent does not type into it. Then press "
            "Enter to continue the run, or type stop and Enter to end it: ",
            end="",
            file=out,
            flush=True,
        )
        line = await _read_line(self._stdin or sys.stdin)
        if line == "":  # end of input: nobody can answer
            print("", file=out, flush=True)
            return False
        return line.strip().lower() not in STOP_ANSWERS


async def _read_line(stream: TextIO) -> str:
    """One line from ``stream`` without blocking the event loop or its shutdown."""
    loop = asyncio.get_running_loop()
    answer: asyncio.Future[str] = loop.create_future()

    def deliver(line: str) -> None:
        if not answer.done():
            answer.set_result(line)

    def fail(error: BaseException) -> None:
        if not answer.done():
            answer.set_exception(error)

    def read() -> None:
        try:
            line = stream.readline()
        except Exception as error:  # handed to the waiting coroutine
            _call_soon(loop, fail, error)
        else:
            _call_soon(loop, deliver, line)

    threading.Thread(target=read, name="handoff-input", daemon=True).start()
    return await answer


def _call_soon[T](loop: asyncio.AbstractEventLoop, callback: Callable[[T], None], value: T) -> None:
    # RuntimeError: the run ended (for example Ctrl+C) while the person was being asked.
    with contextlib.suppress(RuntimeError):
        loop.call_soon_threadsafe(callback, value)
