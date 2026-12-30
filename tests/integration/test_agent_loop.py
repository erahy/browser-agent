"""The agent loop end to end: real headless Chromium, the local demo site, a scripted model.

The decision model is ScriptedDecisionModel (deterministic replay, not an LLM). Steps that need
an element look it up by name in the observation the loop passes them, as a model would.
"""

import re
from typing import Any

import pytest

from browser_agent.actions import ClickAction, FillAction, ScrollAction, SubmitAction
from browser_agent.agent import BrowserAgent
from browser_agent.browser import BrowserSession
from browser_agent.config import BrowserSettings
from browser_agent.decision import (
    ActDecision,
    AskHumanDecision,
    DecisionContext,
    FinishDecision,
    ScriptedDecisionModel,
    ScriptedStep,
    element_id,
)
from browser_agent.demo_server import DemoServer

pytestmark = pytest.mark.browser


def act(action: Any, reason: str = "next step") -> ActDecision:
    return ActDecision(action=action, reason=reason)


def fill(name: str, text: str) -> ScriptedStep:
    return lambda ctx: act(FillAction(agent_id=element_id(ctx, name=name), text=text))


def click(name: str) -> ScriptedStep:
    return lambda ctx: act(ClickAction(agent_id=element_id(ctx, name=name)))


def finish_with_result_count(ctx: DecisionContext) -> FinishDecision:
    match = re.search(r"(\d+) results?", ctx.observation.text)
    assert match is not None, "the results page shows a count"
    count = int(match.group(1))
    return FinishDecision(answer=f"{count} laptops match", data={"count": count})


async def run_goal(
    settings: BrowserSettings,
    demo_server: DemoServer,
    steps: list[ScriptedStep],
    *,
    page: str = "search.html",
    **limits: int,
) -> tuple[Any, ScriptedDecisionModel]:
    model = ScriptedDecisionModel(steps)
    async with BrowserSession(settings.model_copy(update=limits)) as session:
        run = await BrowserAgent(session, model).run(
            "Find laptops with a Ryzen processor", start_url=demo_server.url(page)
        )
    return run, model


async def test_search_goal_runs_observe_decide_act_until_finish(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, model = await run_goal(
        settings,
        demo_server,
        [
            fill("Keywords", "Ryzen"),
            lambda ctx: act(SubmitAction(agent_id=element_id(ctx, name="Search", tag="button"))),
            finish_with_result_count,
        ],
    )

    assert run.status == "finished"
    assert run.answer == "2 laptops match"
    assert run.data == {"count": 2}
    assert [step.decision.kind for step in run.steps if step.decision] == ["act", "act", "finish"]
    assert not any(step.failed for step in run.steps)
    fill_step, submit_step, _ = run.steps
    assert fill_step.result is not None
    assert fill_step.result.success
    assert submit_step.result is not None
    assert submit_step.result.navigated
    assert any("URL changed" in change for change in submit_step.changes)
    assert run.final_url is not None
    assert "q=Ryzen" in run.final_url
    # Each decision saw the page as the previous action left it, plus the history so far.
    assert [len(call.history) for call in model.calls] == [0, 1, 2]
    assert model.calls[2].observation.url == run.final_url
    assert model.remaining == 0


async def test_invalid_answer_is_recorded_and_the_run_continues(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, model = await run_goal(
        settings,
        demo_server,
        [
            {"kind": "act", "action": {"kind": "click"}, "reason": "missing agent id"},
            FinishDecision(answer="done"),
        ],
    )

    assert run.status == "finished"
    invalid, _ = run.steps
    assert invalid.decision is None
    assert invalid.error is not None
    assert "agent_id" in invalid.error
    assert model.calls[1].history == (invalid,)


async def test_refused_actions_stop_the_run_after_too_many_failures_in_a_row(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    missing = act(ClickAction(agent_id="e999"), "element that does not exist")
    run, _ = await run_goal(
        settings, demo_server, [missing] * 5, max_consecutive_failures=2, max_steps=10
    )

    assert run.status == "too_many_failures"
    assert len(run.steps) == 2
    assert all(step.error and step.error.startswith("element_not_found") for step in run.steps)


async def test_a_successful_step_resets_the_failure_count(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    missing = act(ClickAction(agent_id="e999"))
    run, _ = await run_goal(
        settings,
        demo_server,
        [missing, fill("Keywords", "Aero"), missing, FinishDecision(answer="done")],
        max_consecutive_failures=2,
    )
    assert run.status == "finished"
    assert [step.failed for step in run.steps] == [True, False, True, False]


async def test_step_budget_is_enforced(settings: BrowserSettings, demo_server: DemoServer) -> None:
    scroll = act(ScrollAction(direction="down", amount=50))
    run, model = await run_goal(settings, demo_server, [scroll] * 10, max_steps=3)

    assert run.status == "step_budget_exhausted"
    assert len(run.steps) == 3
    assert [call.steps_left for call in model.calls] == [3, 2, 1]


async def test_captcha_page_hands_over_to_a_human_without_asking_the_model(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, model = await run_goal(settings, demo_server, [], page="verify.html")

    assert run.status == "needs_human"
    assert "CAPTCHA" in run.reason
    assert run.steps == ()
    assert model.calls == []


async def test_captcha_reached_by_an_action_stops_the_run_before_the_next_decision(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, model = await run_goal(
        settings, demo_server, [click("human verification")], page="index.html"
    )
    assert run.status == "needs_human"
    assert run.final_url is not None
    assert run.final_url.endswith("/verify.html")
    assert len(run.steps) == 1
    assert len(model.calls) == 1


async def test_login_page_reached_by_an_action_stops_the_run_before_the_next_decision(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    secret = "not-a-real-password"
    run, model = await run_goal(
        settings,
        demo_server,
        [click("Account"), fill("Password", secret), FinishDecision(answer="signed in")],
        page="index.html",
    )

    assert run.status == "needs_human"
    assert run.reason.startswith("a login form (visible password field) is shown on ")
    assert run.reason.endswith("/account.html; a human must sign in")
    assert run.final_url is not None
    assert run.final_url.endswith("/account.html")
    # The model was asked once (for the click); the fill it would have sent never came.
    assert len(run.steps) == 1
    assert len(model.calls) == 1
    assert model.remaining == 2


async def test_login_page_as_start_page_hands_over_without_asking_the_model(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, model = await run_goal(settings, demo_server, [], page="account.html")

    assert run.status == "needs_human"
    assert "login form" in run.reason
    assert run.steps == ()
    assert model.calls == []


async def test_ask_human_decision_ends_the_run(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, _ = await run_goal(
        settings, demo_server, [AskHumanDecision(reason="the goal needs my account password")]
    )
    assert run.status == "needs_human"
    assert run.reason == "the goal needs my account password"
    assert len(run.steps) == 1


async def test_unreachable_start_page_is_a_browser_error(settings: BrowserSettings) -> None:
    model = ScriptedDecisionModel([])
    async with BrowserSession(settings) as session:
        run = await BrowserAgent(session, model).run("anything", start_url="http://127.0.0.1:9/")
    assert run.status == "browser_error"
    assert model.calls == []


async def test_a_missing_start_page_is_named_to_the_model_and_warned_about(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, model = await run_goal(
        settings,
        demo_server,
        [lambda ctx: FinishDecision(answer="the page does not exist")],
        page="no-such-page.html",
    )

    (note,) = model.calls[0].start_notes
    assert "HTTP error 404 (" in note
    assert "this is an error page" in note
    assert run.status == "finished", "an error page can still be worked with"
    assert run.start_notes == (note,)
    (warning,) = run.warnings
    assert warning.startswith("the start page answered with HTTP error 404")


async def test_a_dialog_on_the_start_page_is_quoted_with_every_decision(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, model = await run_goal(
        settings,
        demo_server,
        [
            click("Delete saved search"),
            lambda ctx: FinishDecision(answer="the searches were updated"),
        ],
        page="alert.html",
    )

    welcome = (
        "Dialog (alert) opened and was dismissed; it said "
        "'Welcome back! Your saved searches were updated.'"
    )
    assert [context.start_notes for context in model.calls] == [(welcome,), (welcome,)]
    assert not any("Welcome back" in change for change in run.steps[0].changes)
    assert run.warnings == (), "a dialog does not weaken the result"


async def test_an_ordinary_start_page_leaves_no_notes(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, model = await run_goal(
        settings, demo_server, [lambda ctx: FinishDecision(answer="nothing to do")]
    )

    assert model.calls[0].start_notes == ()
    assert (run.start_notes, run.warnings) == ((), ())


async def test_events_of_an_earlier_run_in_the_session_are_not_start_notes(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    model = ScriptedDecisionModel([lambda ctx: FinishDecision(answer="done")] * 2)
    async with BrowserSession(settings) as session:
        agent = BrowserAgent(session, model)
        await agent.run("Read the page", start_url=demo_server.url("alert.html"))
        second = await agent.run("Read the page", start_url=demo_server.url("search.html"))

    assert second.start_notes == ()


async def test_empty_goal_is_rejected(settings: BrowserSettings) -> None:
    async with BrowserSession(settings) as session:
        with pytest.raises(ValueError, match="goal"):
            await BrowserAgent(session, ScriptedDecisionModel([])).run("   ")
