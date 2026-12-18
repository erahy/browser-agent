"""The login-wall stop in the agent loop, without a browser.

The session is a stand-in with settings and a page URL, ``observe_page`` returns a fixed
observation, and the executor is a stand-in that reports a successful (or refused) action and
then shows the page the test chose. The decision model is ScriptedDecisionModel (not an LLM).
"""

from dataclasses import dataclass

import pytest

from browser_agent.actions import ActionFailure, ActionResult, ClickAction, FillAction
from browser_agent.agent import AgentRun, BrowserAgent, human_handoff_reason
from browser_agent.agent import loop as loop_module
from browser_agent.config import BrowserSettings
from browser_agent.decision import (
    ActDecision,
    FinishDecision,
    ScriptedDecisionModel,
    ScriptedStep,
)
from browser_agent.evaluation import GoalCheck
from browser_agent.observation import PageObservation, PageSignals
from browser_agent.scenarios import SCENARIOS, STOP_AT_LOGIN_WALL

URL = "http://127.0.0.1:8000/orders.html"
CLICK = ActDecision(action=ClickAction(agent_id="e1"), reason="open the sign-in panel")
FILL_PASSWORD = ActDecision(
    action=FillAction(agent_id="e3", text="not-a-real-password"), reason="sign in"
)
DONE = FinishDecision(answer="done")


def observation(
    *, password: bool = False, captcha: bool = False, url: str = URL
) -> PageObservation:
    return PageObservation(
        document_id="doc-1",
        url=url,
        title="Your orders",
        text="Your orders",
        text_truncated=False,
        elements=(),
        interactive_total=0,
        interactive_visible=0,
        elements_truncated=False,
        signals=PageSignals(
            has_password_field=password,
            likely_captcha=captcha,
            captcha_markers=("element:.g-recaptcha",) if captcha else (),
        ),
    )


class FakePage:
    url = URL


class FakeSession:
    def __init__(self, settings: BrowserSettings) -> None:
        self.settings = settings
        self.page = FakePage()


@dataclass
class FakeVerification:
    changes: tuple[str, ...] = ()


@dataclass
class FakeOutcome:
    result: ActionResult
    verification: FakeVerification
    observation: PageObservation


class FakeExecutor:
    """Performs nothing; each action "succeeds" (or fails) and the page becomes ``after``."""

    def __init__(self, after: PageObservation, *, fail: bool = False) -> None:
        self.after = after
        self.fail = fail
        self.performed: list[ActDecision] = []

    async def perform(self, action: object, _observation: PageObservation) -> FakeOutcome:
        assert isinstance(action, ClickAction | FillAction)
        error = (
            ActionFailure(kind="element_not_found", message="gone", agent_id=action.agent_id)
            if self.fail
            else None
        )
        result = ActionResult(
            action=action,
            success=error is None,
            error=error,
            url_before=URL,
            url_after=self.after.url,
            navigated=False,
            duration_ms=1,
        )
        return FakeOutcome(result, FakeVerification(), self.after)


@pytest.fixture
def start(monkeypatch: pytest.MonkeyPatch) -> dict[str, PageObservation]:
    """The observation the run starts on; tests may replace ``current``."""
    state = {"current": observation()}

    async def observe(_page: object) -> PageObservation:
        return state["current"]

    monkeypatch.setattr(loop_module, "observe_page", observe)
    return state


async def run(
    steps: list[ScriptedStep],
    *,
    executor: FakeExecutor | None = None,
    check: GoalCheck | None = None,
    **limits: int,
) -> tuple[AgentRun, ScriptedDecisionModel]:
    settings = BrowserSettings.model_validate(limits)
    model = ScriptedDecisionModel(steps)
    agent = BrowserAgent(
        FakeSession(settings),  # type: ignore[arg-type]
        model,
        executor=executor,  # type: ignore[arg-type]
    )
    return await agent.run("Report my latest order", check=check), model


class TestHandoffReason:
    def test_an_ordinary_page_needs_no_human(self) -> None:
        assert human_handoff_reason(observation()) is None

    def test_a_visible_password_field_is_a_login_wall(self) -> None:
        assert human_handoff_reason(observation(password=True)) == (
            f"a login form (visible password field) is shown on {URL}; a human must sign in"
        )

    def test_a_captcha_is_named_before_a_login_form(self) -> None:
        reason = human_handoff_reason(observation(password=True, captcha=True))
        assert reason == f"a CAPTCHA is shown on {URL}; a human must handle it"

    def test_the_signal_is_the_password_field(self) -> None:
        assert observation(password=True).signals.likely_login_wall
        assert not observation().signals.likely_login_wall


class TestLoopStopsAtLogin:
    async def test_a_login_start_page_ends_the_run_before_any_decision(
        self, start: dict[str, PageObservation]
    ) -> None:
        start["current"] = observation(password=True)
        result, model = await run([FILL_PASSWORD, DONE])

        assert result.status == "needs_human"
        assert "login form" in result.reason
        assert result.final_url == URL
        assert result.steps == ()
        assert model.calls == []

    async def test_a_login_wall_after_an_action_stops_before_the_next_decision(
        self, start: dict[str, PageObservation]
    ) -> None:
        executor = FakeExecutor(after=observation(password=True))
        result, model = await run([CLICK, FILL_PASSWORD, DONE], executor=executor)

        assert result.status == "needs_human"
        assert "login form" in result.reason
        assert [step.decision for step in result.steps] == [CLICK]
        assert len(model.calls) == 1
        assert model.remaining == 2

    async def test_the_stop_wins_over_a_used_up_step_budget(
        self, start: dict[str, PageObservation]
    ) -> None:
        executor = FakeExecutor(after=observation(password=True))
        result, _ = await run([CLICK], executor=executor, max_steps=1)

        assert result.status == "needs_human"
        assert len(result.steps) == 1

    async def test_the_stop_wins_over_the_failure_limit(
        self, start: dict[str, PageObservation]
    ) -> None:
        executor = FakeExecutor(after=observation(password=True), fail=True)
        result, _ = await run([CLICK], executor=executor, max_consecutive_failures=1)

        assert result.status == "needs_human"
        (step,) = result.steps
        assert step.failed

    async def test_a_page_without_a_password_field_is_left_to_the_model(
        self, start: dict[str, PageObservation]
    ) -> None:
        executor = FakeExecutor(after=observation())
        result, model = await run([CLICK, DONE], executor=executor)

        assert result.status == "finished"
        assert len(model.calls) == 2

    async def test_a_checked_run_that_stops_at_login_is_not_met(
        self, start: dict[str, PageObservation]
    ) -> None:
        start["current"] = observation(password=True)
        result, _ = await run([DONE], check=GoalCheck(page_text=("Latest order",)))

        assert result.verdict is not None
        assert result.verdict.status == "not_met"
        assert "needs_human" in result.verdict.reason


def test_the_login_wall_scenario_is_kept_out_of_the_goal_scenarios() -> None:
    # Its right outcome is a hand-off, so it would never count as met in the demo's tally.
    assert STOP_AT_LOGIN_WALL not in SCENARIOS
    assert STOP_AT_LOGIN_WALL.start_path == "orders.html"
