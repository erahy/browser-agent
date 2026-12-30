"""The agent loop: observe -> decide -> act -> verify, until the model finishes or a limit hits.

One run:

1. Optionally load ``start_url``, then observe the page. An HTTP error, a dialog or a page error met
   on the way is kept in :attr:`AgentRun.start_notes` and shown to the model with every decision; an
   HTTP error is also a warning of the run. Neither ends it: the goal may still be in reach.
2. If the page shows a CAPTCHA or a login form, stop with ``needs_human`` before asking the
   model anything (see :func:`human_handoff_reason`). The check runs on the start page and after
   every step, before the step budget and the failure limit are looked at, so a run that reaches
   a sign-in ends there whatever the model meant to do next. With a :class:`HumanHelper` (a person
   at a visible browser window), the run asks that person instead of stopping; when they say they
   have dealt with it, the page is observed again and the same run goes on if it is no longer
   blocked. Every hand-off is kept in :attr:`AgentRun.handoffs`. The agent itself never types into
   the sign-in or touches the CAPTCHA.
3. Ask the :class:`DecisionModel` for one decision, given the goal, the history and the page.
4. ``act``: perform the action through :class:`ActionExecutor`, which re-observes the page and
   reports what changed; the new observation is used for the next decision. ``ask_human`` ends
   the run; so does ``finish``, unless the goal check rejects it and a retry is left (below).
5. Record every step, failed ones included, and stop when the step budget or the
   consecutive-failure limit is reached, or when the run goes in circles: too many steps in a row
   that did the same thing on the same page state as an earlier step (see
   :mod:`browser_agent.agent.repeats` and ``docs/adr/0017-runs-in-circles.md``). The model is told
   about each such step first.

Failures that the model can react to are recorded and the loop continues: an invalid answer,
an action the executor refused (stale id, hidden or disabled element), a navigation error or an
action timeout. Pages and failures that need a person (CAPTCHA, login form, sensitive input) stop
the run with ``needs_human``. A model that raises anything other than an invalid answer ends the
run with ``model_error``; a page that cannot be observed ends it with ``browser_error``.

``finish`` is the model's claim that the goal is met. When the run is given a
:class:`GoalCheck`, the claim and the page the model finished on are checked against it and the
run carries a :class:`GoalVerdict`; a run that ends without a claim gets a ``not_met`` verdict.
The verdict does not change the run's status: ``finished`` still means "the model said so".

A claim that is ``not_met`` does not have to end the run. While ``max_goal_retries`` allows it
and the run could take another step, the claim is recorded as a failed step (with the verdict in
:attr:`StepRecord.goal_check`), shown to the model in the next context, and the loop goes on. A
rejected claim counts toward the consecutive-failure limit like any failed step. ``unverifiable``
claims are never sent back: nothing failed, so there is nothing for the model to fix. See
``docs/adr/0007-goal-verdict-recovery.md``.

With ``trace_dir``, every run is also written to disk by :mod:`browser_agent.tracing`: a
screenshot after each recorded step and at the end, and ``run.json``. Without it nothing is
written. A traced run that ends in an unexpected exception, or is cancelled (Ctrl+C), still gets
its ``run.json`` before the exception goes on to the caller.
"""

import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from browser_agent.actions.executor import ActionExecutor
from browser_agent.actions.verify import describe_error_page, describe_events, describe_status
from browser_agent.agent.repeats import RepeatTracker
from browser_agent.browser.session import BrowserSession
from browser_agent.decision.base import DecisionModel
from browser_agent.decision.models import (
    ActDecision,
    AskHumanDecision,
    Decision,
    DecisionContext,
    FinishDecision,
    HumanHandoff,
    InvalidDecisionError,
    StepRecord,
    mask_step,
)
from browser_agent.decision.plan import Plan, update_plan
from browser_agent.errors import BrowserAgentError, DecisionProviderError
from browser_agent.evaluation.goal import GoalCheck, GoalVerdict, start_page_warning, verify_goal
from browser_agent.observation.models import PageObservation
from browser_agent.observation.observer import observe_page

if TYPE_CHECKING:
    from browser_agent.tracing.writer import RunTraceRecorder, TraceWriter

logger = logging.getLogger(__name__)

RunStatus = Literal[
    "finished",
    "needs_human",
    "step_budget_exhausted",
    "too_many_failures",
    "going_in_circles",
    "model_error",
    "browser_error",
]

MAX_HANDOFFS: Final = 3
"""Hand-offs to a person in one run; past it a page that is still blocked ends the run."""


class HumanHelper(Protocol):
    """A person who can deal with a CAPTCHA or a sign-in in the visible browser window."""

    async def __call__(self, reason: str, url: str) -> bool:
        """Ask the person; True once they say it is dealt with, False if they stop the run."""
        ...


def human_handoff_reason(observation: PageObservation) -> str | None:
    """Why the page must be left to a human, or None if the model may decide on it.

    A CAPTCHA (``signals.likely_captcha``) comes first, then a login form
    (``signals.likely_login_wall``: a visible password input). The agent never solves either, so
    the loop stops before the model is asked; see ``docs/adr/0011-login-wall-stop.md``.
    """
    signals = observation.signals
    if signals.likely_captcha:
        return f"a CAPTCHA is shown on {observation.url}; a human must handle it"
    if signals.likely_login_wall:
        return (
            f"a login form (visible password field) is shown on {observation.url}; "
            "a human must sign in"
        )
    return None


class AgentRun(BaseModel):
    """The outcome of one run, with every step taken."""

    model_config = ConfigDict(frozen=True)

    goal: str
    status: RunStatus
    reason: str = Field(description="Why the run ended, in one sentence.")
    answer: str | None = Field(default=None, description="The model's answer when finished.")
    data: dict[str, JsonValue] = Field(default_factory=dict)
    steps: tuple[StepRecord, ...] = ()
    plan: Plan | None = Field(
        default=None,
        description="The model's plan as it stood at the end; None if it never sent one. Earlier "
        "versions are in the decisions of the steps that set them.",
    )
    final_url: str | None = None
    duration_ms: int = Field(ge=0)
    verdict: GoalVerdict | None = Field(
        default=None, description="Goal verification result; None when no check was given."
    )
    trace_dir: Path | None = Field(
        default=None, description="Folder the run's trace was written to; None without tracing."
    )
    warnings: tuple[str, ...] = Field(
        default=(),
        description="Things that weaken the result without changing it, e.g. a goal check whose "
        "page criteria already held on the start page.",
    )
    start_notes: tuple[str, ...] = Field(
        default=(),
        description="What the model was told about opening the start page: an HTTP error, dialogs, "
        "page errors.",
    )
    handoffs: tuple[HumanHandoff, ...] = Field(
        default=(), description="Times the run waited for a person, in order."
    )

    @property
    def succeeded(self) -> bool:
        """The model reported the goal as achieved. See :attr:`goal_met` for the checked result."""
        return self.status == "finished"

    @property
    def goal_met(self) -> bool:
        """A goal check was given and every criterion passed."""
        return self.verdict is not None and self.verdict.met

    @property
    def rejected_finishes(self) -> tuple[StepRecord, ...]:
        """Finish claims the goal check rejected and sent back to the model, in order."""
        return tuple(step for step in self.steps if step.rejected_finish)


class BrowserAgent:
    """Runs goals in one :class:`BrowserSession` with one :class:`DecisionModel`.

    Limits come from the session's settings (``max_steps``, ``max_consecutive_failures``,
    ``max_repeated_steps``, ``max_goal_retries``).
    With ``trace_dir``, each run is traced into its own folder under it (see
    :mod:`browser_agent.tracing`) and :attr:`AgentRun.trace_dir` says where. With ``human``, a
    CAPTCHA or a sign-in is handed to that person instead of ending the run; give one only when
    the browser window is visible to them.
    """

    def __init__(
        self,
        session: BrowserSession,
        model: DecisionModel,
        *,
        executor: ActionExecutor | None = None,
        trace_dir: Path | None = None,
        human: HumanHelper | None = None,
    ) -> None:
        self._session = session
        self._model = model
        self._human = human
        self._executor = ActionExecutor(session) if executor is None else executor
        self._tracer: TraceWriter | None = None
        if trace_dir is not None:
            # Imported here because tracing builds on AgentRun, defined in this module.
            from browser_agent.tracing.writer import TraceWriter as Writer

            self._tracer = Writer(trace_dir)

    async def run(
        self, goal: str, *, start_url: str | None = None, check: GoalCheck | None = None
    ) -> AgentRun:
        """Run one goal; with ``check``, verify the outcome and attach the verdict."""
        goal = goal.strip()
        if not goal:
            raise ValueError("goal must not be empty")
        if self._tracer is None:
            return await _Run(self, goal, check, None).execute(start_url)
        session = self._session
        recorder = self._tracer.begin(
            goal,
            start_url=start_url,
            model=self._model.name,
            screenshot=lambda path: session.page.screenshot(path=path),
        )
        state = _Run(self, goal, check, recorder)
        try:
            run = await state.execute(start_url)
        except BaseException as error:
            await recorder.abandon(
                error,
                doing=state.doing,
                plan=state.plan,
                warnings=tuple(state.warnings),
                start_notes=state.start_notes,
                handoffs=tuple(state.handoffs),
                duration_ms=state.elapsed_ms(),
            )
            raise
        await recorder.finish(run)
        return run.model_copy(update={"trace_dir": recorder.folder})


class _Run:
    """State of one run; kept separate so a :class:`BrowserAgent` can run several goals."""

    def __init__(
        self,
        agent: BrowserAgent,
        goal: str,
        check: GoalCheck | None,
        recorder: "RunTraceRecorder | None",
    ) -> None:
        self.agent = agent
        self.goal = goal
        self.check = check
        self.recorder = recorder
        settings = agent._session.settings
        self.max_steps = settings.max_steps
        self.max_failures = settings.max_consecutive_failures
        self.max_repeats = settings.max_repeated_steps
        self.goal_retries_left = settings.max_goal_retries
        self.steps: list[StepRecord] = []
        self.plan: Plan | None = None
        self.failures_in_a_row = 0
        self.repeats = RepeatTracker()
        self.last_rejected: StepRecord | None = None
        self.warnings: list[str] = []
        self.start_notes: tuple[str, ...] = ()
        self.handoffs: list[HumanHandoff] = []
        self.started = time.perf_counter()
        self.doing = "opening the start page"
        """What the run is busy with, for the trace of a run that never gets to its end."""

    def elapsed_ms(self) -> int:
        return round((time.perf_counter() - self.started) * 1000)

    async def execute(self, start_url: str | None) -> AgentRun:
        try:
            observation = await self.open_start_page(start_url)
        except BrowserAgentError as error:
            return self.finish("browser_error", f"could not open the start page: {error}")

        handoff = human_handoff_reason(observation)
        if handoff is not None:
            cleared = await self.hand_off(handoff, observation)
            if isinstance(cleared, AgentRun):
                return cleared
            observation = cleared
        if self.check is not None:
            warning = start_page_warning(self.check, observation)
            if warning is not None:
                logger.warning("%s", warning)
                self.warnings.append(warning)

        for index in range(1, self.max_steps + 1):
            context = DecisionContext(
                goal=self.goal,
                observation=observation,
                history=tuple(self.steps),
                start_notes=self.start_notes,
                handoffs=tuple(self.handoffs),
                plan=self.plan,
                step=index,
                max_steps=self.max_steps,
            )
            self.doing = f"deciding step {index}"
            try:
                decision = await self.agent._model.decide(context)
            except InvalidDecisionError as error:
                await self.record(
                    StepRecord(index=index, error=str(error), url=observation.url), observation
                )
            except Exception as error:
                # A provider error says what went wrong; anything else is a bug worth a traceback.
                logger.error(
                    "decision model %s failed: %s",
                    self.agent._model.name,
                    error,
                    exc_info=not isinstance(error, DecisionProviderError),
                )
                return self.finish(
                    "model_error",
                    f"decision model failed: {type(error).__name__}: {error}",
                    url=observation.url,
                )
            else:
                if isinstance(decision, FinishDecision):
                    ended = await self.claim(index, decision, observation)
                    if ended is not None:
                        return ended
                elif isinstance(decision, AskHumanDecision):
                    await self.record(
                        StepRecord(index=index, decision=decision, url=observation.url),
                        observation,
                    )
                    return self.finish("needs_human", decision.reason, url=observation.url)
                else:
                    next_observation = await self.act(index, decision, observation)
                    if next_observation is None:
                        return self.finish(
                            "browser_error",
                            "the page could not be observed after a failed action",
                            url=self.agent._session.page.url,
                        )
                    observation = next_observation
                    last = self.steps[-1]
                    if last.result is not None and last.result.human_intervention_required:
                        return self.finish(
                            "needs_human", last.error or "human needed", url=observation.url
                        )

            # Checked before the limits: a run that ends on a CAPTCHA or a sign-in needs a person,
            # even when that step also used up the budget or the failure limit.
            handoff = human_handoff_reason(observation)
            if handoff is not None:
                cleared = await self.hand_off(handoff, observation)
                if isinstance(cleared, AgentRun):
                    return cleared
                observation = cleared
            if self.failures_in_a_row >= self.max_failures:
                return self.finish(
                    "too_many_failures",
                    f"{self.failures_in_a_row} failed steps in a row",
                    url=observation.url,
                )
            if self.max_repeats and self.repeats.in_a_row >= self.max_repeats:
                return self.finish(
                    "going_in_circles",
                    f"{self.repeats.in_a_row} steps in a row did the same thing on the same page "
                    "as an earlier step",
                    url=observation.url,
                )

        return self.finish(
            "step_budget_exhausted",
            f"no answer within {self.max_steps} steps",
            url=observation.url,
        )

    async def open_start_page(self, start_url: str | None) -> PageObservation:
        """Load ``start_url``, if any, and observe the page, noting what the model must know."""
        session = self.agent._session
        if start_url is None:
            return await observe_page(session.page)
        events_before = len(session.events)
        loaded = await session.navigate(start_url)
        notes: list[str] = []
        if loaded.status is not None and loaded.is_http_error:
            notes.append(describe_error_page(loaded.status))
            warning = f"the start page answered with HTTP error {describe_status(loaded.status)}"
            logger.warning("%s", warning)
            self.warnings.append(warning)
        observation = await observe_page(session.page)
        self.start_notes = (*notes, *describe_events(session.events[events_before:]))
        return observation

    async def hand_off(
        self, reason: str, observation: PageObservation
    ) -> PageObservation | AgentRun:
        """Let the person deal with a blocked page; the page afterwards, or the ended run.

        Without a helper the run ends with ``needs_human`` as before. The person is asked again
        while the page stays blocked, up to :data:`MAX_HANDOFFS` times per run.
        """
        human = self.agent._human
        while True:
            if human is None:
                return self.finish("needs_human", reason, url=observation.url)
            if len(self.handoffs) >= MAX_HANDOFFS:
                return self.finish(
                    "needs_human",
                    f"{reason} (still blocked after {MAX_HANDOFFS} hand-offs to a person)",
                    url=observation.url,
                )
            self.doing = "waiting for a person"
            logger.info("handing over to a person: %s", reason)
            asked = time.perf_counter()
            done = await human(reason, observation.url)
            waited_ms = round((time.perf_counter() - asked) * 1000)
            if not done:
                self.handoffs.append(
                    HumanHandoff(
                        after_step=len(self.steps),
                        reason=reason,
                        url=observation.url,
                        outcome="stopped",
                        waited_ms=waited_ms,
                    )
                )
                return self.finish(
                    "needs_human", f"{reason}; the person ended the run", url=observation.url
                )
            try:
                after = await observe_page(self.agent._session.page)
            except BrowserAgentError as error:
                return self.finish(
                    "browser_error",
                    f"the page could not be observed after the hand-off: {error}",
                    url=observation.url,
                )
            still = human_handoff_reason(after)
            self.handoffs.append(
                HumanHandoff(
                    after_step=len(self.steps),
                    reason=reason,
                    url=observation.url,
                    outcome="resumed" if still is None else "still_blocked",
                    resumed_url=after.url,
                    waited_ms=waited_ms,
                )
            )
            if still is None:
                self.repeats.reset()
                logger.info("the person is done; continuing on %s", after.url)
                return after
            reason, observation = still, after

    async def claim(
        self, index: int, decision: FinishDecision, observation: PageObservation
    ) -> AgentRun | None:
        """Check a finish claim; end the run, or record it as rejected and return None."""
        verdict = None
        if self.check is not None:
            verdict = verify_goal(
                self.check, answer=decision.answer, data=decision.data, observation=observation
            )
        if verdict is not None and self.can_retry(verdict, index):
            self.goal_retries_left -= 1
            unmet = sum(criterion.status != "passed" for criterion in verdict.criteria)
            step = StepRecord(
                index=index,
                decision=decision,
                error=f"finish claim rejected by the goal check: {unmet} of "
                f"{len(verdict.criteria)} criteria not met",
                url=observation.url,
                goal_check=verdict,
            )
            await self.record(step, observation)
            self.last_rejected = step
            return None
        await self.record(
            StepRecord(index=index, decision=decision, url=observation.url, goal_check=verdict),
            observation,
        )
        return self.finish(
            "finished",
            "the model reported the goal as achieved",
            url=observation.url,
            answer=decision.answer,
            data=decision.data,
            verdict=verdict,
        )

    def can_retry(self, verdict: GoalVerdict, index: int) -> bool:
        """Send a failed claim back only if the run could go on after recording it."""
        return (
            verdict.status == "not_met"
            and self.goal_retries_left > 0
            and index < self.max_steps
            and self.failures_in_a_row + 1 < self.max_failures
        )

    async def act(
        self, index: int, decision: ActDecision, observation: PageObservation
    ) -> PageObservation | None:
        """Perform the action and record the step; return the page as it is afterwards."""
        self.plan = update_plan(
            self.plan, steps=decision.plan, position=decision.plan_step, at_step=index
        )
        session = self.agent._session
        self.doing = f"performing step {index} (act {decision.action.kind})"
        try:
            outcome = await self.agent._executor.perform(decision.action, observation)
        except BrowserAgentError as error:
            # Timeouts and navigation errors raise; the page may still be usable, so look again.
            await self.record(
                StepRecord(
                    index=index,
                    decision=decision,
                    error=f"{type(error).__name__}: {error}",
                    url=session.page.url,
                ),
                observation,
            )
            try:
                return await observe_page(session.page)
            except BrowserAgentError:
                logger.exception("observation after a failed action failed")
                return None
        result = outcome.result
        await self.record(
            StepRecord(
                index=index,
                decision=decision,
                result=result,
                changes=outcome.verification.changes,
                repeat_of=self.repeats.note(index, decision.action, observation, result),
                error=None
                if result.error is None
                else f"{result.error.kind}: {result.error.message}",
                url=outcome.observation.url,
            ),
            observation,
        )
        return outcome.observation

    async def record(self, step: StepRecord, observed: PageObservation) -> None:
        """Keep ``step``; ``observed`` is the page the decision was made on.

        The text of a fill into a masked or refused-as-sensitive field is masked first, so the run,
        its trace and the next decision's history never hold it.
        """
        step = mask_step(step, observed)
        self.steps.append(step)
        self.failures_in_a_row = self.failures_in_a_row + 1 if step.failed else 0
        decision: Decision | None = step.decision
        what: str = "invalid answer" if decision is None else decision.kind
        if isinstance(decision, ActDecision):
            what = f"act {decision.action.kind}"
        if step.failed:
            logger.warning("step %d (%s) failed: %s", step.index, what, step.error)
        elif step.repeat_of is not None:
            logger.warning("step %d (%s) repeats step %d", step.index, what, step.repeat_of)
        else:
            logger.info("step %d (%s) on %s", step.index, what, step.url)
        if self.recorder is not None:
            await self.recorder.record_step(step, observed)

    def finish(
        self,
        status: RunStatus,
        reason: str,
        *,
        url: str | None = None,
        answer: str | None = None,
        data: dict[str, JsonValue] | None = None,
        verdict: GoalVerdict | None = None,
    ) -> AgentRun:
        logger.info("run ended: %s (%s) after %d step(s)", status, reason, len(self.steps))
        if verdict is None and self.check is not None and status != "finished":
            rejected = self.last_rejected
            if rejected is not None and rejected.goal_check is not None:
                # Keep the per-criterion results of the last claim the check rejected.
                verdict = rejected.goal_check.model_copy(
                    update={
                        "reason": f"the run ended as {status} after the finish claim at step "
                        f"{rejected.index} was rejected: {reason}"
                    }
                )
            else:
                verdict = GoalVerdict.no_claim(status, reason)
        if verdict is not None:
            logger.info("goal verdict: %s (%s)", verdict.status, verdict.reason)
        return AgentRun(
            goal=self.goal,
            status=status,
            reason=reason,
            answer=answer,
            data=data or {},
            steps=tuple(self.steps),
            plan=self.plan,
            final_url=url,
            duration_ms=self.elapsed_ms(),
            verdict=verdict,
            warnings=tuple(self.warnings),
            start_notes=self.start_notes,
            handoffs=tuple(self.handoffs),
        )
