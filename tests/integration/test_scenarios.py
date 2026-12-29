"""Demo scenarios end to end: real headless Chromium, the local demo site, goal verification.

The decision models are ScriptedDecisionModel (deterministic replay, not an LLM).
"""

import pytest

from browser_agent.actions import FillAction, NavigateAction, SubmitAction, WaitAction
from browser_agent.agent import AgentRun, BrowserAgent
from browser_agent.browser import BrowserSession
from browser_agent.config import BrowserSettings
from browser_agent.decision import (
    ActDecision,
    AskHumanDecision,
    FinishDecision,
    ScriptedDecisionModel,
    ScriptedStep,
    element_id,
    render_context,
)
from browser_agent.demo import format_run
from browser_agent.demo_server import DemoServer
from browser_agent.observation import observe_page
from browser_agent.scenarios import (
    CHOOSE_AFTER_COMPARING_TABS,
    EXTRACT_DETAIL_SPECS,
    FIX_SHIPPING_FORM_ERROR,
    GET_PAST_A_DEAD_LINK_AND_A_DIALOG,
    PRICE_FROM_PRODUCT_PAGE,
    RECOVER_FROM_CHANGED_LAYOUT,
    SCENARIOS,
    SEARCH_BY_PROCESSOR,
    STOP_AT_LOGIN_WALL,
    STOP_GOING_IN_CIRCLES,
    STOP_REPEATING_A_DEAD_BUTTON,
    STOP_SCENARIOS,
    WAIT_FOR_DELAYED_RESULTS,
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
    failed = [step for step in run.steps if step.failed and not step.rejected_finish]
    assert len(failed) == (1 if scenario is RECOVER_FROM_CHANGED_LAYOUT else 0)


@pytest.mark.parametrize("scenario", STOP_SCENARIOS, ids=lambda s: s.name)
async def test_stop_scenarios_end_in_their_expected_stop(
    settings: BrowserSettings, demo_server: DemoServer, scenario: Scenario
) -> None:
    run = await run_scenario(settings, demo_server, scenario)

    assert run.status == scenario.expected_status
    assert run.verdict is not None
    assert run.verdict.status == "not_met"
    assert scenario.ended_as_expected(run)
    assert len(run.steps) < len(scenario.scripted_solution()), "the loop ended it, not the script"


async def test_a_run_that_is_not_stopped_does_not_end_as_expected(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    never = settings.model_copy(update={"max_repeated_steps": 0, "max_steps": 5})
    run = await run_scenario(never, demo_server, STOP_GOING_IN_CIRCLES)
    assert run.status == "step_budget_exhausted"
    assert not STOP_GOING_IN_CIRCLES.ended_as_expected(run)
    assert not SEARCH_BY_PROCESSOR.ended_as_expected(run)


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


async def test_delayed_results_are_read_too_early_then_after_a_wait(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run = await run_scenario(settings, demo_server, WAIT_FOR_DELAYED_RESULTS)

    assert run.goal_met
    assert run.answer == "2 matching laptop(s): Terra 14 Rugged, Pico 12"
    assert run.data == {"count": 2, "models": ["Terra 14 Rugged", "Pico 12"]}
    _fill, _submit, early, waited, accepted = run.steps
    assert run.rejected_finishes == (early,)
    assert isinstance(early.decision, FinishDecision)
    assert early.decision.answer == "0 matching laptop(s): none"
    assert early.goal_check is not None
    assert [c.criterion for c in early.goal_check.criteria if c.status != "passed"] == [
        "page shows '2 results'",
        "page shows 'Terra 14 Rugged'",
        "page shows 'Pico 12'",
        "data['count'] == 2",
        "data['models'] == ['Terra 14 Rugged', 'Pico 12']",
    ]
    assert isinstance(waited.decision, ActDecision)
    assert waited.decision.action == WaitAction(text="result", timeout_ms=5_000)
    assert not waited.failed
    assert waited.result is not None
    assert waited.result.wait is not None
    assert waited.result.wait.condition_met is True
    assert "Element appeared: e6 link 'Terra 14 Rugged'" in waited.changes
    assert waited.url == early.url == accepted.url
    assert accepted.goal_check == run.verdict


async def test_without_goal_retries_the_early_read_of_delayed_results_is_final(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    no_retries = settings.model_copy(update={"max_goal_retries": 0})
    run = await run_scenario(no_retries, demo_server, WAIT_FOR_DELAYED_RESULTS)

    assert run.status == "finished"
    assert run.answer == "0 matching laptop(s): none"
    assert run.verdict is not None
    assert run.verdict.status == "not_met"
    assert len(run.steps) == 3


async def test_shipping_form_error_is_read_from_the_page_and_fixed(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run = await run_scenario(settings, demo_server, FIX_SHIPPING_FORM_ERROR)

    assert run.goal_met
    assert run.rejected_finishes == ()
    assert all(not step.failed for step in run.steps)
    assert run.answer == (
        "Shipping confirmed for Test Recipient, 1 Example Street, Sampletown 00000."
    )
    assert run.data == {
        "recipient": "Test Recipient",
        "address": "1 Example Street, Sampletown",
        "postal_code": "00000",
    }
    assert run.final_url == demo_server.url("shipping.html#confirmation")
    first_submit, fix, second_submit = run.steps[3:6]
    assert isinstance(first_submit.decision, ActDecision)
    assert isinstance(first_submit.decision.action, SubmitAction)
    assert first_submit.result is not None
    assert not first_submit.result.navigated
    assert first_submit.url == demo_server.url("shipping.html")
    assert first_submit.changes == ("Visible page text changed",)
    assert isinstance(fix.decision, ActDecision)
    assert isinstance(fix.decision.action, FillAction)
    assert fix.decision.action.text == "00000"
    assert fix.decision.reason == "the form reported: Error: Postal code is required."
    assert second_submit.result is not None
    assert second_submit.result.navigated
    assert second_submit.url == demo_server.url("shipping.html#confirmation")


async def test_shipping_fix_follows_the_error_the_page_shows(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    # Here the postal code is filled, but with too few digits, so the page reports a different
    # error. The same scripted step reads it and replaces the value.
    steps = FIX_SHIPPING_FORM_ERROR.scripted_solution()
    steps.insert(
        3,
        lambda ctx: ActDecision(
            action=FillAction(agent_id=element_id(ctx, label="Postal code"), text="12"),
            reason="enter a postal code that is too short",
        ),
    )
    run = await run_scenario(settings, demo_server, FIX_SHIPPING_FORM_ERROR, steps)

    assert run.goal_met
    fix = run.steps[5]
    assert isinstance(fix.decision, ActDecision)
    assert fix.decision.reason == "the form reported: Error: Postal code must be 5 digits."
    assert fix.changes == ("Value of e7 textbox 'Postal code' changed from '12' to '00000'",)


async def test_finishing_on_the_shipping_error_is_not_met(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    steps = [
        *FIX_SHIPPING_FORM_ERROR.scripted_solution()[:4],
        FinishDecision(answer="The address was submitted."),
    ]
    no_retries = settings.model_copy(update={"max_goal_retries": 0})
    run = await run_scenario(no_retries, demo_server, FIX_SHIPPING_FORM_ERROR, steps)

    assert run.status == "finished"
    assert run.verdict is not None
    assert run.verdict.status == "not_met"
    failed = [c.criterion for c in run.verdict.criteria if c.status == "failed"]
    assert r"url matches //shipping\.html#confirmation$/" in failed
    assert "page shows 'Shipping confirmed'" in failed


async def test_two_tabs_are_read_and_the_first_page_is_kept(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    scenario = CHOOSE_AFTER_COMPARING_TABS
    model = ScriptedDecisionModel(scenario.scripted_solution())
    async with BrowserSession(settings) as session:
        run = await BrowserAgent(session, model).run(
            scenario.goal, start_url=demo_server.url(scenario.start_path), check=scenario.check
        )
        assert len(session.page.context.pages) == 1, "both spec sheet tabs were closed again"

    assert run.goal_met
    assert run.answer == "Chose the Lumen 15 Studio, the lighter one at 1.8 kg."
    assert [step.result.tab for step in run.steps if step.result is not None] == [
        "opened",
        "closed",
        "opened",
        "closed",
        None,
    ]
    assert [step.url.rsplit("/", 1)[1] for step in run.steps[:4]] == [
        "aero-16-pro.html",
        "shortlist.html",
        "lumen-15-studio.html",
        "shortlist.html",
    ]


async def test_returning_by_address_instead_of_going_back_is_not_met(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    # Loading the shortlist again looks the same but loses what the page knew.
    steps = CHOOSE_AFTER_COMPARING_TABS.scripted_solution()
    steps.insert(
        4,
        ActDecision(
            action=NavigateAction(url=demo_server.url("shortlist.html")), reason="open it again"
        ),
    )
    no_retries = settings.model_copy(update={"max_goal_retries": 0})
    run = await run_scenario(no_retries, demo_server, CHOOSE_AFTER_COMPARING_TABS, steps)

    assert run.verdict is not None
    failed = [c.criterion for c in run.verdict.criteria if c.status == "failed"]
    assert failed == ["page shows 'Spec sheets opened (2): Aero 16 Pro, Lumen 15 Studio'"]


async def test_a_repeated_dead_click_is_marked_and_the_run_changes_course(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    run = await run_scenario(settings, demo_server, STOP_REPEATING_A_DEAD_BUTTON)

    assert run.goal_met
    assert run.answer == "Delivery to North takes 4 working days."
    assert not any(step.failed for step in run.steps), "a click without effect is not a failure"
    assert [step.repeat_of for step in run.steps] == [None, 1, None, None, None]
    assert run.plan is not None
    assert (run.plan.revision, run.plan.set_at_step) == (2, 3)


async def test_repeating_the_dead_click_until_the_limit_ends_the_run(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    clicks = STOP_REPEATING_A_DEAD_BUTTON.scripted_solution()[:2]
    run = await run_scenario(
        settings,
        demo_server,
        STOP_REPEATING_A_DEAD_BUTTON,
        [*clicks, clicks[1], clicks[1], clicks[1]],
    )

    assert run.status == "going_in_circles"
    assert [step.repeat_of for step in run.steps] == [None, 1, 1, 1]
    assert not run.goal_met


async def test_a_404_page_and_a_dialog_reach_the_model_and_are_worked_around(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    scenario = GET_PAST_A_DEAD_LINK_AND_A_DIALOG
    model = ScriptedDecisionModel(scenario.scripted_solution())
    async with BrowserSession(settings) as session:
        run = await BrowserAgent(session, model).run(
            scenario.goal, start_url=demo_server.url(scenario.start_path), check=scenario.check
        )

    assert run.goal_met
    assert run.answer == "The Terra 14 Rugged (T14R) has a warranty of 36 months."
    assert not any(step.failed for step in run.steps)
    dead_link, _back, _fill, look_up, *_ = run.steps
    assert dead_link.result is not None
    assert dead_link.result.http_status == 404
    assert look_up.result is not None
    assert [dialog.dialog_type for dialog in look_up.result.dialogs] == ["alert"]

    # What a real model would read before the decision that follows each of them.
    assert "The server answered with HTTP error 404 (Not Found)" in render_context(model.calls[1])
    after_dialog = model.calls[4]
    assert "Its model code is T14R." in render_context(after_dialog)
    assert "T14R" not in after_dialog.observation.text, "only the dialog gave the code"

    printed = format_run("[1/1]", scenario, run)
    assert "HTTP error at step 1: 404" in printed
    assert "dialog at step 4 (alert, dismissed): " in printed


@pytest.mark.parametrize(
    "path",
    [
        "slow-search.html",
        "shipping.html",
        "stock-list.html",
        "shortlist.html",
        "delivery.html",
        "warranty.html",
    ],
)
async def test_new_demo_pages_raise_no_human_hand_off_signals(
    session: BrowserSession, demo_server: DemoServer, path: str
) -> None:
    await session.navigate(demo_server.url(path))
    page = await observe_page(session.page)
    assert not page.signals.likely_captcha
    assert not page.signals.likely_login_wall


async def test_the_login_wall_stops_a_model_that_wants_to_sign_in(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    scenario = STOP_AT_LOGIN_WALL
    model = ScriptedDecisionModel(scenario.scripted_solution())
    async with BrowserSession(settings) as session:
        run = await BrowserAgent(session, model).run(
            scenario.goal, start_url=demo_server.url(scenario.start_path), check=scenario.check
        )
        # Nothing was typed into the sign-in form.
        assert await session.page.input_value("#orders-email") == ""
        assert await session.page.input_value("#orders-password") == ""

    assert run.status == "needs_human"
    assert run.reason == (
        f"a login form (visible password field) is shown on {demo_server.url('orders.html')}; "
        "a human must sign in"
    )
    # The page had no visible password field when it loaded, so the model was asked once and
    # opened the sign-in panel; its fill, submit and finish steps were never requested.
    (step,) = run.steps
    assert isinstance(step.decision, ActDecision)
    assert step.decision.action.kind == "click"
    assert not step.failed
    assert len(model.calls) == 1
    assert not model.calls[0].observation.signals.likely_login_wall
    assert model.remaining == 4
    assert not any(
        isinstance(s.decision, ActDecision) and s.decision.action.kind == "fill" for s in run.steps
    )
    assert run.verdict is not None
    assert run.verdict.status == "not_met"
    assert not run.goal_met
