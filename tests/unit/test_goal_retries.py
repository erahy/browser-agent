"""Goal-verdict recovery in the agent loop, without a browser.

The session is a stand-in with settings and a page URL, and ``observe_page`` is replaced by a
function that returns a fixed observation, so only finish claims and invalid answers are used
(no action reaches a browser). The decision model is ScriptedDecisionModel (not an LLM).
"""

import pytest
from pydantic import JsonValue

from browser_agent.agent import AgentRun, BrowserAgent
from browser_agent.agent import loop as loop_module
from browser_agent.config import BrowserSettings
from browser_agent.decision import (
    FinishDecision,
    ScriptedDecisionModel,
    ScriptedStep,
    render_context,
)
from browser_agent.evaluation import GoalCheck
from browser_agent.observation import PageObservation, PageSignals

URL = "http://127.0.0.1:8000/search.html?q=Ryzen"
CHECK = GoalCheck(page_text=("2 results",), data={"count": 2})
WRONG = FinishDecision(answer="3 laptops", data={"count": 3})
RIGHT = FinishDecision(answer="2 laptops", data={"count": 2})
INVALID: dict[str, JsonValue] = {"kind": "act"}


def observation(
    *, text: str = "Search laptops 2 results", truncated: bool = False
) -> PageObservation:
    return PageObservation(
        document_id="doc-1",
        url=URL,
        title="Search",
        text=text,
        text_truncated=truncated,
        elements=(),
        interactive_total=0,
        interactive_visible=0,
        elements_truncated=False,
        signals=PageSignals(has_password_field=False, likely_captcha=False, captcha_markers=()),
    )


class FakePage:
    url = URL


class FakeSession:
    def __init__(self, settings: BrowserSettings) -> None:
        self.settings = settings
        self.page = FakePage()


@pytest.fixture
def page(monkeypatch: pytest.MonkeyPatch) -> dict[str, PageObservation]:
    """The observation every ``observe_page`` call returns; tests may replace ``current``."""
    state = {"current": observation()}

    async def observe(_page: object) -> PageObservation:
        return state["current"]

    monkeypatch.setattr(loop_module, "observe_page", observe)
    return state


async def run(
    steps: list[ScriptedStep],
    *,
    check: GoalCheck | None = CHECK,
    **limits: int,
) -> tuple[AgentRun, ScriptedDecisionModel]:
    settings = BrowserSettings.model_validate(limits)
    model = ScriptedDecisionModel(steps)
    agent = BrowserAgent(FakeSession(settings), model)  # type: ignore[arg-type]
    return await agent.run("Find the Ryzen laptops", check=check), model


@pytest.mark.usefixtures("page")
class TestRetryBound:
    async def test_zero_retries_ends_on_the_first_claim(self) -> None:
        result, model = await run([WRONG, RIGHT], max_goal_retries=0)

        assert result.status == "finished"
        assert result.answer == "3 laptops"
        assert result.verdict is not None
        assert result.verdict.status == "not_met"
        assert len(model.calls) == 1
        (step,) = result.steps
        assert not step.failed, "with no retries a failed claim is final, as before"
        assert step.goal_check == result.verdict
        assert result.rejected_finishes == ()

    async def test_one_retry_lets_the_model_recover(self) -> None:
        result, _ = await run([WRONG, RIGHT], max_goal_retries=1)

        assert result.status == "finished"
        assert result.goal_met
        assert result.answer == "2 laptops"
        first, second = result.steps
        assert first.rejected_finish
        assert first.error == "finish claim rejected by the goal check: 1 of 2 criteria not met"
        assert first.goal_check is not None
        assert first.goal_check.status == "not_met"
        assert [(c.criterion, c.status, c.detail) for c in first.goal_check.criteria] == [
            ("page shows '2 results'", "passed", "found on the final page"),
            ("data['count'] == 2", "failed", "got 3"),
        ]
        assert not second.failed
        assert second.goal_check == result.verdict
        assert result.rejected_finishes == (first,)

    async def test_the_next_decision_sees_the_rejection(self) -> None:
        _, model = await run([WRONG, RIGHT], max_goal_retries=1)

        context = model.calls[1]
        assert context.rejected_finish is not None
        assert context.rejected_finish.index == 1
        prompt = render_context(context)
        assert "Your finish claim at step 1 was rejected: the goal is not met yet." in prompt
        assert "- data['count'] has a wrong value: got 3" in prompt

    async def test_exhausted_retries_end_with_the_final_verdict(self) -> None:
        result, model = await run([WRONG, WRONG, RIGHT], max_goal_retries=1)

        assert len(model.calls) == 2
        assert result.status == "finished"
        assert result.verdict is not None
        assert result.verdict.status == "not_met"
        first, second = result.steps
        assert first.rejected_finish
        assert not second.failed
        assert second.goal_check == result.verdict
        assert len(result.rejected_finishes) == 1

    async def test_each_retry_is_spent_once(self) -> None:
        result, model = await run([WRONG, WRONG, WRONG, RIGHT], max_goal_retries=2)

        assert len(model.calls) == 3
        assert [step.rejected_finish for step in result.steps] == [True, True, False]
        assert not result.goal_met

    async def test_without_a_check_a_finish_always_ends_the_run(self) -> None:
        result, model = await run([WRONG, RIGHT], check=None, max_goal_retries=1)

        assert len(model.calls) == 1
        assert result.verdict is None
        assert result.steps[0].goal_check is None
        assert not result.steps[0].failed


async def test_unverifiable_claims_are_not_retried(page: dict[str, PageObservation]) -> None:
    page["current"] = observation(text="Search laptops 2 res", truncated=True)

    result, model = await run([RIGHT, RIGHT], max_goal_retries=1)

    assert len(model.calls) == 1
    assert result.status == "finished"
    assert result.verdict is not None
    assert result.verdict.status == "unverifiable"
    assert result.rejected_finishes == ()
    assert not result.steps[0].failed


@pytest.mark.usefixtures("page")
class TestOtherLimits:
    async def test_no_retry_on_the_last_allowed_step(self) -> None:
        result, model = await run([INVALID, WRONG, RIGHT], max_steps=2, max_goal_retries=1)

        assert len(model.calls) == 2
        assert result.status == "finished"
        assert result.verdict is not None
        assert result.verdict.status == "not_met"
        assert result.rejected_finishes == ()

    async def test_no_retry_when_the_rejection_would_hit_the_failure_limit(self) -> None:
        result, model = await run(
            [INVALID, WRONG, RIGHT], max_consecutive_failures=2, max_goal_retries=1
        )

        assert len(model.calls) == 2
        assert result.status == "finished"
        assert result.verdict is not None
        assert result.verdict.status == "not_met"

    async def test_a_rejection_counts_toward_the_failure_limit(self) -> None:
        result, model = await run(
            [WRONG, INVALID, INVALID, RIGHT], max_consecutive_failures=3, max_goal_retries=1
        )

        assert len(model.calls) == 3
        assert result.status == "too_many_failures"
        assert result.verdict is not None
        assert result.verdict.status == "not_met"
        assert result.verdict.reason == (
            "the run ended as too_many_failures after the finish claim at step 1 was rejected: "
            "3 failed steps in a row"
        )
        assert [c.status for c in result.verdict.criteria] == ["passed", "failed"]

    async def test_a_run_that_ends_after_a_rejection_keeps_the_rejected_criteria(self) -> None:
        result, _ = await run([WRONG], max_goal_retries=1)

        assert result.status == "model_error", "the script ran out after the rejection"
        assert result.verdict is not None
        assert result.verdict.status == "not_met"
        assert result.verdict.reason.startswith(
            "the run ended as model_error after the finish claim at step 1 was rejected"
        )
        assert result.rejected_finishes == result.steps


@pytest.mark.usefixtures("page")
class TestStartPageWarning:
    async def test_a_check_already_met_on_the_start_page_is_warned_about(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        result, _ = await run([RIGHT])

        assert result.goal_met
        (warning,) = result.warnings
        assert warning.startswith("the start page already meets every page criterion")
        assert "page shows '2 results'" in warning
        assert warning in caplog.text

    async def test_no_warning_when_the_page_criteria_do_not_hold_yet(self) -> None:
        result, _ = await run([RIGHT], check=GoalCheck(page_text=("Lumen 13",)))
        assert result.warnings == ()

    async def test_no_warning_without_a_check(self) -> None:
        result, _ = await run([RIGHT], check=None)
        assert result.warnings == ()
