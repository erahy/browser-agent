"""A page that replaces its controls: real headless Chromium, the local demo site, scripted models.

``stock-list.html`` draws its laptops as a table; ticking "In stock only" draws them again as
cards, in another order and with other buttons. Ids seen before that belong to removed elements.
"""

import pytest

from browser_agent.actions import ClickAction
from browser_agent.agent import AgentRun, BrowserAgent
from browser_agent.browser import BrowserSession
from browser_agent.decision import (
    ActDecision,
    Decision,
    DecisionContext,
    FinishDecision,
    ScriptedDecisionModel,
    element_id,
)
from browser_agent.demo import format_run
from browser_agent.demo_server import DemoServer
from browser_agent.observation import PageObservation, observe_page
from browser_agent.scenarios import RECOVER_FROM_CHANGED_LAYOUT

pytestmark = pytest.mark.browser


async def run_scenario(session: BrowserSession, server: DemoServer) -> AgentRun:
    scenario = RECOVER_FROM_CHANGED_LAYOUT
    model = ScriptedDecisionModel(scenario.scripted_solution())
    return await BrowserAgent(session, model).run(
        scenario.goal, start_url=server.url(scenario.start_path), check=scenario.check
    )


def button_names(observation: PageObservation) -> list[str]:
    return [element.name for element in observation.elements if element.tag == "button"]


async def test_the_old_control_fails_and_the_new_one_is_found(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    run = await run_scenario(session, demo_server)

    _tick, stale_click, new_click, _finish = run.steps
    assert stale_click.result is not None
    assert stale_click.result.error is not None
    assert stale_click.result.error.kind == "element_not_found"
    assert isinstance(stale_click.decision, ActDecision)
    assert isinstance(stale_click.decision.action, ClickAction)
    assert isinstance(new_click.decision, ActDecision)
    assert isinstance(new_click.decision.action, ClickAction)
    assert new_click.decision.action.agent_id != stale_click.decision.action.agent_id
    assert not new_click.failed
    assert run.goal_met
    assert run.data == {"processor": "AMD Ryzen 7 8845HS", "memory": "32 GB"}


async def test_the_failed_click_opens_nothing(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    run = await run_scenario(session, demo_server)

    assert run.steps[1].changes == ()
    # The page lists every laptop whose specs were opened, so a click on a wrong one would show.
    assert "Opened (1): Lumen 15 Studio" in (await observe_page(session.page)).text


async def test_the_plan_is_revised_after_the_failure(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    run = await run_scenario(session, demo_server)
    assert run.plan is not None
    assert (run.plan.revision, run.plan.set_at_step) == (2, 3)


async def test_the_demo_output_shows_the_failed_step(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    run = await run_scenario(session, demo_server)
    lines = format_run("[7/7]", RECOVER_FROM_CHANGED_LAYOUT, run).splitlines()
    [failed] = [line for line in lines if line.startswith("  failed step")]
    assert failed.startswith("  failed step 2: element_not_found: ")


async def test_filtering_changes_the_labels_and_the_order(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    await session.navigate(demo_server.url("stock-list.html"))
    before = await observe_page(session.page)
    await session.page.get_by_label("In stock only").check()
    after = await observe_page(session.page)

    assert button_names(before)[1:4] == [
        "Details of Aero 16 Pro",
        "Details of Lumen 13",
        "Details of Lumen 15 Studio",
    ]
    assert button_names(after) == [
        "View specs: Aero 14",
        "View specs: Terra 14 Rugged",
        "View specs: Lumen 15 Studio",
        "View specs: Aero 16 Pro",
    ]
    old_ids = {element.agent_id for element in before.elements if element.tag == "button"}
    assert old_ids.isdisjoint(element.agent_id for element in after.elements)


class SlowModel:
    """Test double: the page changes by itself while the first decision is being made."""

    name = "slow-test-double"

    def __init__(self, session: BrowserSession) -> None:
        self.session = session
        self.calls = 0

    async def decide(self, context: DecisionContext) -> Decision:
        self.calls += 1
        if self.calls == 1:
            target = element_id(context, name="Details of Lumen 15 Studio")
            await self.session.page.evaluate("document.getElementById('in-stock').click()")
        elif self.calls == 2:
            target = element_id(context, name="View specs: Lumen 15 Studio")
        else:
            return FinishDecision(answer="opened")
        return ActDecision(action=ClickAction(agent_id=target), reason="open the specs")


async def test_a_page_that_changes_while_the_model_decides_is_seen_on_the_next_turn(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    run = await BrowserAgent(session, SlowModel(session)).run(
        "Open the specs", start_url=demo_server.url("stock-list.html")
    )
    first, second, _finish = run.steps
    assert first.error is not None
    assert first.error.startswith("element_not_found")
    assert not second.failed
    assert "Opened (1): Lumen 15 Studio" in (await observe_page(session.page)).text
