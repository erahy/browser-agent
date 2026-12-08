"""The agent loop: observe -> decide -> act -> verify, until the model finishes or a limit hits.

One run:

1. Optionally load ``start_url``, then observe the page.
2. If the page shows a CAPTCHA, stop with ``needs_human`` before asking the model anything.
3. Ask the :class:`DecisionModel` for one decision, given the goal, the history and the page.
4. ``act``: perform the action through :class:`ActionExecutor`, which re-observes the page and
   reports what changed; the new observation is used for the next decision. ``finish`` and
   ``ask_human`` end the run.
5. Record every step, failed ones included, and stop when the step budget or the
   consecutive-failure limit is reached.

Failures that the model can react to are recorded and the loop continues: an invalid answer,
an action the executor refused (stale id, hidden or disabled element), a navigation error or an
action timeout. Failures that need a person (CAPTCHA, sensitive input) stop the run with
``needs_human``. A model that raises anything other than an invalid answer ends the run with
``model_error``; a page that cannot be observed ends it with ``browser_error``.

``finish`` is the model's claim that the goal is met. When the run is given a
:class:`GoalCheck`, the claim and the page the model finished on are checked against it and the
run carries a :class:`GoalVerdict`; a run that ends without a claim gets a ``not_met`` verdict.
The verdict does not change the run's status: ``finished`` still means "the model said so".
"""

import logging
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from browser_agent.actions.executor import ActionExecutor
from browser_agent.browser.session import BrowserSession
from browser_agent.decision.base import DecisionModel
from browser_agent.decision.models import (
    ActDecision,
    AskHumanDecision,
    Decision,
    DecisionContext,
    FinishDecision,
    InvalidDecisionError,
    StepRecord,
)
from browser_agent.errors import BrowserAgentError
from browser_agent.evaluation.goal import GoalCheck, GoalVerdict, verify_goal
from browser_agent.observation.models import PageObservation
from browser_agent.observation.observer import observe_page

logger = logging.getLogger(__name__)

RunStatus = Literal[
    "finished",
    "needs_human",
    "step_budget_exhausted",
    "too_many_failures",
    "model_error",
    "browser_error",
]


class AgentRun(BaseModel):
    """The outcome of one run, with every step taken."""

    model_config = ConfigDict(frozen=True)

    goal: str
    status: RunStatus
    reason: str = Field(description="Why the run ended, in one sentence.")
    answer: str | None = Field(default=None, description="The model's answer when finished.")
    data: dict[str, JsonValue] = Field(default_factory=dict)
    steps: tuple[StepRecord, ...] = ()
    final_url: str | None = None
    duration_ms: int = Field(ge=0)
    verdict: GoalVerdict | None = Field(
        default=None, description="Goal verification result; None when no check was given."
    )

    @property
    def succeeded(self) -> bool:
        """The model reported the goal as achieved. See :attr:`goal_met` for the checked result."""
        return self.status == "finished"

    @property
    def goal_met(self) -> bool:
        """A goal check was given and every criterion passed."""
        return self.verdict is not None and self.verdict.met


class BrowserAgent:
    """Runs goals in one :class:`BrowserSession` with one :class:`DecisionModel`.

    Limits come from the session's settings (``max_steps``, ``max_consecutive_failures``).
    """

    def __init__(
        self,
        session: BrowserSession,
        model: DecisionModel,
        *,
        executor: ActionExecutor | None = None,
    ) -> None:
        self._session = session
        self._model = model
        self._executor = ActionExecutor(session) if executor is None else executor

    async def run(
        self, goal: str, *, start_url: str | None = None, check: GoalCheck | None = None
    ) -> AgentRun:
        """Run one goal; with ``check``, verify the outcome and attach the verdict."""
        goal = goal.strip()
        if not goal:
            raise ValueError("goal must not be empty")
        return await _Run(self, goal, check).execute(start_url)


class _Run:
    """State of one run; kept separate so a :class:`BrowserAgent` can run several goals."""

    def __init__(self, agent: BrowserAgent, goal: str, check: GoalCheck | None) -> None:
        self.agent = agent
        self.goal = goal
        self.check = check
        settings = agent._session.settings
        self.max_steps = settings.max_steps
        self.max_failures = settings.max_consecutive_failures
        self.steps: list[StepRecord] = []
        self.failures_in_a_row = 0
        self.started = time.perf_counter()

    async def execute(self, start_url: str | None) -> AgentRun:
        session = self.agent._session
        try:
            if start_url is not None:
                await session.navigate(start_url)
            observation = await observe_page(session.page)
        except BrowserAgentError as error:
            return self.finish("browser_error", f"could not open the start page: {error}")

        for index in range(1, self.max_steps + 1):
            if observation.signals.likely_captcha:
                return self.finish(
                    "needs_human",
                    f"a CAPTCHA is shown on {observation.url}; a human must handle it",
                    url=observation.url,
                )
            context = DecisionContext(
                goal=self.goal,
                observation=observation,
                history=tuple(self.steps),
                step=index,
                max_steps=self.max_steps,
            )
            try:
                decision = await self.agent._model.decide(context)
            except InvalidDecisionError as error:
                self.record(StepRecord(index=index, error=str(error), url=observation.url))
            except Exception as error:
                logger.exception("decision model %s failed", self.agent._model.name)
                return self.finish(
                    "model_error",
                    f"decision model failed: {type(error).__name__}: {error}",
                    url=observation.url,
                )
            else:
                if isinstance(decision, FinishDecision):
                    self.record(StepRecord(index=index, decision=decision, url=observation.url))
                    verdict = None
                    if self.check is not None:
                        verdict = verify_goal(
                            self.check,
                            answer=decision.answer,
                            data=decision.data,
                            observation=observation,
                        )
                    return self.finish(
                        "finished",
                        "the model reported the goal as achieved",
                        url=observation.url,
                        answer=decision.answer,
                        data=decision.data,
                        verdict=verdict,
                    )
                if isinstance(decision, AskHumanDecision):
                    self.record(StepRecord(index=index, decision=decision, url=observation.url))
                    return self.finish("needs_human", decision.reason, url=observation.url)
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

            if self.failures_in_a_row >= self.max_failures:
                return self.finish(
                    "too_many_failures",
                    f"{self.failures_in_a_row} failed steps in a row",
                    url=observation.url,
                )

        return self.finish(
            "step_budget_exhausted",
            f"no answer within {self.max_steps} steps",
            url=observation.url,
        )

    async def act(
        self, index: int, decision: ActDecision, observation: PageObservation
    ) -> PageObservation | None:
        """Perform the action and record the step; return the page as it is afterwards."""
        session = self.agent._session
        try:
            outcome = await self.agent._executor.perform(decision.action, observation)
        except BrowserAgentError as error:
            # Timeouts and navigation errors raise; the page may still be usable, so look again.
            self.record(
                StepRecord(
                    index=index,
                    decision=decision,
                    error=f"{type(error).__name__}: {error}",
                    url=session.page.url,
                )
            )
            try:
                return await observe_page(session.page)
            except BrowserAgentError:
                logger.exception("observation after a failed action failed")
                return None
        result = outcome.result
        self.record(
            StepRecord(
                index=index,
                decision=decision,
                result=result,
                changes=outcome.verification.changes,
                error=None
                if result.error is None
                else f"{result.error.kind}: {result.error.message}",
                url=outcome.observation.url,
            )
        )
        return outcome.observation

    def record(self, step: StepRecord) -> None:
        self.steps.append(step)
        self.failures_in_a_row = self.failures_in_a_row + 1 if step.failed else 0
        decision: Decision | None = step.decision
        what: str = "invalid answer" if decision is None else decision.kind
        if isinstance(decision, ActDecision):
            what = f"act {decision.action.kind}"
        if step.failed:
            logger.warning("step %d (%s) failed: %s", step.index, what, step.error)
        else:
            logger.info("step %d (%s) on %s", step.index, what, step.url)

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
            final_url=url,
            duration_ms=round((time.perf_counter() - self.started) * 1000),
            verdict=verdict,
        )
