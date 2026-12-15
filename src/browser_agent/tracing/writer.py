"""Run traces on disk: one folder per run with ``run.json`` and a PNG after every step.

Layout of one trace::

    <base_dir>/20261209T101530Z-find-the-laptops-with-an-amd-ryzen/
        step-001.png
        step-002.png
        final.png
        run.json

``run.json`` is a :class:`RunTrace`, written with pydantic from the same models the agent uses
(:class:`StepRecord`, :class:`GoalVerdict`), so ``RunTrace.model_validate_json`` reads it back.
A screenshot that cannot be taken is recorded as ``screenshot: null`` with
``screenshot_error`` and never ends the run.

Values the page masks stay masked: the text of a ``fill`` aimed at a masked field (password,
one-time code, card data), or refused as sensitive input, is replaced with :data:`MASK`.
"""

import asyncio
import logging
import re
import unicodedata
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from browser_agent.actions.models import FillAction
from browser_agent.agent.loop import AgentRun, RunStatus
from browser_agent.config import BrowserSettings
from browser_agent.decision.models import ActDecision, StepRecord
from browser_agent.decision.plan import Plan
from browser_agent.evaluation.goal import GoalVerdict
from browser_agent.observation.models import PageObservation

logger = logging.getLogger(__name__)

MASK = "********"
RUN_FILE = "run.json"
FINAL_SCREENSHOT = "final.png"
SLUG_MAX_CHARS = 40

type Screenshotter = Callable[[Path], Awaitable[object]]
"""Writes a PNG of the current page to the given path."""

_NOT_SLUG = re.compile(r"[^a-z0-9]+")


class TracedStep(StepRecord):
    """A :class:`StepRecord` with the screenshot taken right after it."""

    screenshot: str | None = Field(description="PNG file name in the trace folder, if taken.")
    screenshot_error: str | None = None


class RunTrace(BaseModel):
    """Contents of ``run.json``."""

    model_config = ConfigDict(frozen=True)

    format_version: Literal[1] = 1
    goal: str
    start_url: str | None
    model: str = Field(description="Name of the decision model that drove the run.")
    started_at: datetime
    status: RunStatus
    reason: str
    answer: str | None
    data: dict[str, JsonValue]
    final_url: str | None
    duration_ms: int = Field(ge=0)
    verdict: GoalVerdict | None
    plan: Plan | None = Field(
        default=None, description="The model's plan at the end of the run, if it sent one."
    )
    steps: tuple[TracedStep, ...]
    final_screenshot: str | None
    final_screenshot_error: str | None = None


def slugify(text: str, *, max_chars: int = SLUG_MAX_CHARS) -> str:
    """Lowercase ASCII letters, digits and single hyphens; cut at a word boundary; never empty."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = _NOT_SLUG.sub("-", ascii_text.lower()).strip("-")
    if len(slug) > max_chars:
        cut = slug[: max_chars + 1]
        slug = cut.rsplit("-", 1)[0] if "-" in cut else slug[:max_chars]
    return slug.strip("-") or "run"


def mask_step(step: StepRecord, observed: PageObservation) -> StepRecord:
    """``step`` with the text of a fill into a masked or refused-as-sensitive field masked."""
    decision = step.decision
    if not isinstance(decision, ActDecision) or not isinstance(decision.action, FillAction):
        return step
    target = observed.element(decision.action.agent_id)
    refused = (
        step.result is not None
        and step.result.error is not None
        and step.result.error.kind == "sensitive_input_blocked"
    )
    if not refused and (target is None or not target.value_masked):
        return step
    action = decision.action.model_copy(update={"text": MASK})
    update: dict[str, object] = {"decision": decision.model_copy(update={"action": action})}
    if step.result is not None:
        update["result"] = step.result.model_copy(update={"action": action})
    return step.model_copy(update=update)


class TraceWriter:
    """Creates a trace folder per run under ``base_dir``."""

    def __init__(
        self, base_dir: Path, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self.base_dir = base_dir
        self._clock = clock

    @classmethod
    def for_settings(cls, settings: BrowserSettings) -> "TraceWriter":
        """Traces under ``<artifacts_dir>/traces``."""
        return cls(settings.artifacts_dir / "traces")

    def begin(
        self, goal: str, *, start_url: str | None, model: str, screenshot: Screenshotter
    ) -> "RunTraceRecorder":
        """Create the run's folder and return the recorder that fills it."""
        started_at = self._clock().astimezone(UTC)
        stem = f"{started_at:%Y%m%dT%H%M%SZ}-{slugify(goal)}"
        self.base_dir.mkdir(parents=True, exist_ok=True)
        suffix = 1
        while True:
            folder = self.base_dir / (stem if suffix == 1 else f"{stem}-{suffix}")
            try:
                folder.mkdir()
            except FileExistsError:
                suffix += 1
                continue
            break
        return RunTraceRecorder(
            folder,
            goal=goal,
            start_url=start_url,
            model=model,
            started_at=started_at,
            screenshot=screenshot,
        )


class RunTraceRecorder:
    """Records one run into its folder: a screenshot per step, then ``run.json``."""

    def __init__(
        self,
        folder: Path,
        *,
        goal: str,
        start_url: str | None,
        model: str,
        started_at: datetime,
        screenshot: Screenshotter,
    ) -> None:
        self.folder = folder
        self._goal = goal
        self._start_url = start_url
        self._model = model
        self._started_at = started_at
        self._screenshot = screenshot
        self._steps: list[TracedStep] = []

    async def record_step(self, step: StepRecord, observed: PageObservation) -> TracedStep:
        """Take the screenshot for ``step``; ``observed`` is the page the decision was made on."""
        name, error = await self._capture(f"step-{step.index:03d}.png")
        masked = mask_step(step, observed)
        traced = TracedStep.model_validate(
            {**dict(masked), "screenshot": name, "screenshot_error": error}
        )
        self._steps.append(traced)
        return traced

    async def finish(self, run: AgentRun) -> RunTrace:
        """Take the final screenshot and write ``run.json``."""
        name, error = await self._capture(FINAL_SCREENSHOT)
        trace = RunTrace(
            goal=self._goal,
            start_url=self._start_url,
            model=self._model,
            started_at=self._started_at,
            status=run.status,
            reason=run.reason,
            answer=run.answer,
            data=run.data,
            final_url=run.final_url,
            duration_ms=run.duration_ms,
            verdict=run.verdict,
            plan=run.plan,
            steps=tuple(self._steps),
            final_screenshot=name,
            final_screenshot_error=error,
        )
        await asyncio.to_thread(
            (self.folder / RUN_FILE).write_text, trace.model_dump_json(indent=2), encoding="utf-8"
        )
        return trace

    async def _capture(self, name: str) -> tuple[str | None, str | None]:
        try:
            await self._screenshot(self.folder / name)
        except Exception as error:
            message = str(error).strip().splitlines()
            detail = f"{type(error).__name__}: {message[0] if message else 'no message'}"
            logger.warning("trace screenshot %s failed: %s", name, detail)
            return None, detail
        return name, None
