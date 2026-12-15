"""Plans in the agent loop: real headless Chromium, the local demo site, a scripted model."""

from pathlib import Path

import pytest

from browser_agent.actions import ClickAction, ScrollAction
from browser_agent.agent import AgentRun, BrowserAgent
from browser_agent.browser import BrowserSession
from browser_agent.config import BrowserSettings
from browser_agent.decision import (
    ActDecision,
    FinishDecision,
    Plan,
    ScriptedDecisionModel,
    ScriptedStep,
)
from browser_agent.demo import format_run
from browser_agent.demo_server import DemoServer
from browser_agent.scenarios import FIX_SHIPPING_FORM_ERROR, Scenario
from browser_agent.tracing import RUN_FILE, RunTrace

pytestmark = pytest.mark.browser

FIRST = ("Open the details", "Report")
SECOND = ("Scroll to the list", "Report")


async def run(
    settings: BrowserSettings,
    demo_server: DemoServer,
    steps: list[ScriptedStep],
    *,
    scenario: Scenario | None = None,
    trace_dir: Path | None = None,
) -> tuple[AgentRun, ScriptedDecisionModel]:
    model = ScriptedDecisionModel(steps)
    async with BrowserSession(settings) as session:
        agent = BrowserAgent(session, model, trace_dir=trace_dir)
        result = await agent.run(
            "Look around" if scenario is None else scenario.goal,
            start_url=demo_server.url("index.html" if scenario is None else scenario.start_path),
            check=None if scenario is None else scenario.check,
        )
    return result, model


async def test_plan_is_kept_and_can_be_revised_after_a_failed_step(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    scroll = ScrollAction(direction="down", amount=50)
    result, model = await run(
        settings,
        demo_server,
        [
            ActDecision(action=ClickAction(agent_id="e999"), reason="open", plan=FIRST),
            ActDecision(action=scroll, reason="look", plan=SECOND, plan_step=1),
            {"kind": "act", "action": {"kind": "click"}, "reason": "no id", "plan": ["Lost"]},
            ActDecision(action=scroll, reason="look", plan_step=2),
            FinishDecision(answer="done"),
        ],
    )

    assert result.status == "finished"
    assert [call.plan for call in model.calls] == [
        None,
        Plan(steps=FIRST, set_at_step=1),  # Kept although its action failed.
        Plan(steps=SECOND, revision=2, set_at_step=2),
        Plan(steps=SECOND, revision=2, set_at_step=2),  # An invalid answer changes nothing.
        Plan(steps=SECOND, current=2, revision=2, set_at_step=2),
    ]
    assert result.plan == model.calls[-1].plan


async def test_a_wrong_plan_step_does_not_stop_a_valid_action(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    scroll = ScrollAction(direction="down", amount=50)
    result, _ = await run(
        settings,
        demo_server,
        [
            ActDecision(action=scroll, reason="look", plan_step=7),
            FinishDecision(answer="done"),
        ],
    )
    assert result.plan is None
    assert not any(step.failed for step in result.steps)


async def test_shipping_scenario_revises_its_plan_and_the_trace_keeps_both(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    scenario = FIX_SHIPPING_FORM_ERROR
    result, _ = await run(
        settings,
        demo_server,
        scenario.scripted_solution(),
        scenario=scenario,
        trace_dir=tmp_path / "traces",
    )

    assert result.goal_met
    assert result.plan is not None
    assert (result.plan.revision, result.plan.set_at_step, result.plan.current) == (2, 5, 2)
    assert "  plan:    3 steps (revision 2, made at step 5), last on 2\n" in format_run(
        "[1/1]", scenario, result
    )
    assert result.trace_dir is not None
    raw = (result.trace_dir / RUN_FILE).read_text(encoding="utf-8")
    trace = RunTrace.model_validate_json(raw)
    assert trace.plan == result.plan
    plans = [s.decision.plan for s in trace.steps if isinstance(s.decision, ActDecision)]
    assert [plan[0] for plan in plans if plan is not None] == [
        "Fill in the address",
        "Correct the field the form reported",
    ]


async def test_trace_written_before_plans_existed_still_loads(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    result, _ = await run(
        settings, demo_server, [FinishDecision(answer="done")], trace_dir=tmp_path / "traces"
    )
    assert result.trace_dir is not None
    raw = (result.trace_dir / RUN_FILE).read_text(encoding="utf-8")
    old = raw.replace('  "plan": null,\n', "")
    assert old != raw
    assert RunTrace.model_validate_json(old).plan is None
