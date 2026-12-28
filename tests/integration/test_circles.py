"""Runs that go in circles, in real headless Chromium with a scripted model (not an LLM)."""

import re
from pathlib import Path

import pytest

from browser_agent.actions import ClickAction, ScrollAction, WaitAction
from browser_agent.agent import AgentRun, BrowserAgent
from browser_agent.browser import BrowserSession
from browser_agent.config import BrowserSettings
from browser_agent.decision import (
    ActDecision,
    DecisionContext,
    FinishDecision,
    ScriptedDecisionModel,
    ScriptedStep,
    element_id,
    render_context,
)
from browser_agent.demo_server import DemoServer
from browser_agent.tracing import RunTrace
from browser_agent.tracing.report import render_report

pytestmark = pytest.mark.browser

DONE = FinishDecision(answer="done")


def click(name: str) -> ScriptedStep:
    return lambda ctx: ActDecision(
        action=ClickAction(agent_id=element_id(ctx, name=name)), reason=f"open {name}"
    )


def other_page(ctx: DecisionContext) -> ActDecision:
    """Go to the search page from the catalog and back again."""
    name = "Catalog" if "search.html" in ctx.observation.url else "Search"
    return ActDecision(
        action=ClickAction(agent_id=element_id(ctx, name=name, tag="a")), reason="look there"
    )


async def run_goal(
    settings: BrowserSettings,
    url: str,
    steps: list[ScriptedStep],
    *,
    trace_dir: Path | None = None,
    **limits: int,
) -> tuple[AgentRun, ScriptedDecisionModel]:
    model = ScriptedDecisionModel(steps)
    async with BrowserSession(settings.model_copy(update=limits)) as session:
        run = await BrowserAgent(session, model, trace_dir=trace_dir).run("goal", start_url=url)
    return run, model


async def test_a_button_that_does_nothing_more_ends_the_run(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    run, model = await run_goal(
        settings,
        demo_server.url("shortlist.html"),
        [click("Choose Aero 16 Pro")] * 10,
        trace_dir=tmp_path,
    )

    # The first click changes the page and the second is the first one on the changed page.
    assert [step.repeat_of for step in run.steps] == [None, None, 2, 2, 2]
    assert run.status == "going_in_circles"
    assert run.reason.startswith("3 steps in a row")
    assert not any(step.failed for step in run.steps)
    assert "You are going in circles" in render_context(model.calls[3])

    assert run.trace_dir is not None
    trace = RunTrace.model_validate_json((run.trace_dir / "run.json").read_text(encoding="utf-8"))
    assert trace.status == "going_in_circles"
    report = render_report(trace, run.trace_dir)
    assert re.search(r"step 2: same action on the same page", report)


async def test_a_walk_between_two_pages_ends_the_run(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, _ = await run_goal(settings, demo_server.url("index.html"), [other_page] * 10)

    assert run.status == "going_in_circles"
    assert [step.repeat_of for step in run.steps] == [None, None, 1, 2, 1]


async def test_a_model_that_changes_course_goes_on(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    aero = click("Choose Aero 16 Pro")
    run, _ = await run_goal(
        settings,
        demo_server.url("shortlist.html"),
        [aero, aero, aero, aero, click("Choose Lumen 15 Studio"), DONE],
    )
    assert run.status == "finished"


async def test_waits_and_scrolls_that_move_do_not_count(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    wait = ActDecision(action=WaitAction(timeout_ms=20), reason="still loading")
    scroll = ActDecision(action=ScrollAction(amount=5), reason="read on")
    run, _ = await run_goal(
        settings,
        demo_server.url("index.html"),
        [*[wait] * 5, *[scroll] * 5, DONE],
        viewport_height=240,
    )
    assert run.status == "finished"
    assert all(step.repeat_of is None for step in run.steps)
    scrolls = [step.result.scroll for step in run.steps[5:10] if step.result is not None]
    assert all(change is not None and change.moved for change in scrolls)


async def test_the_stop_can_be_turned_off(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run, _ = await run_goal(
        settings,
        demo_server.url("shortlist.html"),
        [click("Choose Aero 16 Pro")] * 7,
        max_repeated_steps=0,
        max_steps=7,
    )
    assert run.status == "step_budget_exhausted"
    assert run.steps[-1].repeat_of == 2
