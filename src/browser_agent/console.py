"""Console output shared by the command-line entry points (``run`` and the demo)."""

import io
import sys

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
