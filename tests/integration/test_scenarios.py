"""Demo scenarios end to end: real headless Chromium, the local demo site, goal verification.

The decision models are ScriptedDecisionModel (deterministic replay, not an LLM).
"""

import pytest

from browser_agent.agent import AgentRun, BrowserAgent
from browser_agent.browser import BrowserSession
from browser_agent.config import BrowserSettings
from browser_agent.decision import (
    AskHumanDecision,
    FinishDecision,
    ScriptedDecisionModel,
    ScriptedStep,
)
from browser_agent.demo_server import DemoServer
from browser_agent.scenarios import (
    EXTRACT_DETAIL_SPECS,
    PRICE_FROM_PRODUCT_PAGE,
    SCENARIOS,
    SEARCH_BY_PROCESSOR,
    Scenario,
)

pytestmark = pytest.mark.browser


async def run_scenario(
    settings: BrowserSettings,
    demo_server: DemoServer,
    scenario: Scenario,
    steps: list[ScriptedStep] | None = None,
    *,
    start_path: str | None = None,
) -> AgentRun:
    model = ScriptedDecisionModel(scenario.scripted_solution() if steps is None else steps)
    async with BrowserSession(settings) as session:
        return await BrowserAgent(session, model).run(
            scenario.goal,
            start_url=demo_server.url(start_path or scenario.start_path),
            check=scenario.check,
        )


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
async def test_scripted_solution_meets_the_goal(
    settings: BrowserSettings, demo_server: DemoServer, scenario: Scenario
) -> None:
    run = await run_scenario(settings, demo_server, scenario)

    assert run.status == "finished"
    assert run.verdict is not None
    assert run.verdict.status == "met", run.verdict.reason
    assert run.goal_met
    assert all(not step.failed or step.rejected_finish for step in run.steps)


async def test_search_result_is_read_from_the_page(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run = await run_scenario(settings, demo_server, SEARCH_BY_PROCESSOR)
    assert run.data == {"count": 2, "models": ["Lumen 13", "Lumen 15 Studio"]}
    assert run.answer == "2 matching laptop(s): Lumen 13, Lumen 15 Studio"


async def test_spec_extraction_reports_the_detail_page_values(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run = await run_scenario(settings, demo_server, EXTRACT_DETAIL_SPECS)
    assert run.data == {"processor": "Intel Core i5-1345U", "memory": "16 GB", "weight": "2.2 kg"}
    assert run.final_url is not None
    assert run.final_url.endswith("/laptops/terra-14-rugged.html")


async def test_a_wrong_finish_claim_is_not_met(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    # Claims success straight away on the unfiltered search page, which lists all 6 laptops.
    # With no goal retries the first claim is final.
    wrong = FinishDecision(answer="3 Ryzen laptops", data={"count": 3})
    no_retries = settings.model_copy(update={"max_goal_retries": 0})
    run = await run_scenario(no_retries, demo_server, SEARCH_BY_PROCESSOR, [wrong])

    assert run.status == "finished", "the model's claim is still recorded as finished"
    assert run.verdict is not None
    assert run.verdict.status == "not_met"
    assert not run.goal_met
    failed = [c.criterion for c in run.verdict.criteria if c.status == "failed"]
    assert failed == [
        r"url matches //search\.html\?(.*&)?q=Ryzen\b/",
        "page shows '2 results'",
        "data['count'] == 2",
        "data['models'] == ['Lumen 13', 'Lumen 15 Studio']",
    ]


async def test_a_run_that_errors_before_finishing_is_not_met(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    steps = EXTRACT_DETAIL_SPECS.scripted_solution()
    run = await run_scenario(
        settings, demo_server, EXTRACT_DETAIL_SPECS, steps, start_path="laptops/aero-14.html"
    )
    # The first scripted step looks for a "Terra 14 Rugged" link, which this page lacks.
    assert run.status == "model_error"
    assert run.verdict is not None
    assert run.verdict.status == "not_met"
    assert run.verdict.reason.startswith("the run ended as model_error without a finish claim")


async def test_handing_over_to_a_human_is_not_met(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    steps: list[ScriptedStep] = [AskHumanDecision(reason="I need help with the search form")]
    run = await run_scenario(settings, demo_server, SEARCH_BY_PROCESSOR, steps)

    assert run.status == "needs_human"
    assert run.verdict is not None
    assert run.verdict.status == "not_met"


async def test_runs_without_a_check_have_no_verdict(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    model = ScriptedDecisionModel([FinishDecision(answer="done")])
    async with BrowserSession(settings) as session:
        run = await BrowserAgent(session, model).run(
            "Look at the catalog", start_url=demo_server.url("index.html")
        )
    assert run.status == "finished"
    assert run.verdict is None
    assert not run.goal_met


async def test_a_rejected_claim_is_followed_by_a_verified_answer(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run = await run_scenario(settings, demo_server, PRICE_FROM_PRODUCT_PAGE)

    assert run.goal_met
    assert run.answer == "The Aero 16 Pro costs $1,349."
    assert run.data == {"model": "Aero 16 Pro", "price": "$1,349"}
    assert run.final_url == demo_server.url("laptops/aero-16-pro.html")
    rejected, click, accepted = run.steps
    assert run.rejected_finishes == (rejected,)
    assert rejected.url == demo_server.url("index.html")
    assert rejected.goal_check is not None
    assert [
        (c.criterion, c.detail) for c in rejected.goal_check.criteria if c.status != "passed"
    ] == [
        (
            r"url matches //laptops/aero-16-pro\.html$/",
            f"final url is {demo_server.url('index.html')}",
        ),
        ("answer mentions '$1,349'", "not found in the answer"),
        ("data['price'] == '$1,349'", "got '$1,499'"),
    ]
    assert click.result is not None
    assert click.result.navigated
    assert accepted.goal_check == run.verdict


async def test_without_goal_retries_the_early_claim_is_final(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    no_retries = settings.model_copy(update={"max_goal_retries": 0})
    run = await run_scenario(no_retries, demo_server, PRICE_FROM_PRODUCT_PAGE)

    assert run.status == "finished"
    assert run.answer == "The Aero 16 Pro costs $1,499."
    assert run.verdict is not None
    assert run.verdict.status == "not_met"
    assert len(run.steps) == 1
    assert run.rejected_finishes == ()


async def test_a_wrong_claim_can_be_recovered_in_another_scenario(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    wrong = FinishDecision(answer="3 Ryzen laptops", data={"count": 3})
    steps = [wrong, *SEARCH_BY_PROCESSOR.scripted_solution()]
    run = await run_scenario(settings, demo_server, SEARCH_BY_PROCESSOR, steps)

    assert run.goal_met
    assert len(run.steps) == 4
    assert [step.rejected_finish for step in run.steps] == [True, False, False, False]
