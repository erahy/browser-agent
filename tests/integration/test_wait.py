"""The wait action in real headless Chromium against the local demo site.

``slow-search.html?q=...`` renders its results with a timer about 1.2 s after the page loads.
The time limits below leave seconds of margin around that, and the tests that need a timeout
wait for a text that never appears, so none of them depends on a close race.
"""

import pytest

from browser_agent.actions import ActionExecutor, WaitAction
from browser_agent.agent import BrowserAgent
from browser_agent.browser import BrowserSession
from browser_agent.config import BrowserSettings
from browser_agent.decision import ActDecision, FinishDecision, ScriptedDecisionModel
from browser_agent.demo_server import DemoServer
from browser_agent.errors import CaptchaBlockedError, WaitTimedOutError
from browser_agent.observation import PageObservation, observe_page

pytestmark = pytest.mark.browser

SLOW_SEARCH = "slow-search.html?q=Fieldcraft"
NEVER_SHOWN = "text this page never shows"

_ADD_CAPTCHA_LATER = """(delay) => {
  setTimeout(() => {
    const widget = document.createElement("div");
    widget.className = "g-recaptcha";
    document.body.append(widget);
  }, delay);
}"""


@pytest.fixture
def executor(session: BrowserSession) -> ActionExecutor:
    return ActionExecutor(session)


async def open_page(session: BrowserSession, url: str) -> PageObservation:
    await session.navigate(url)
    return await observe_page(session.page)


async def test_wait_ends_when_the_text_appears(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url(SLOW_SEARCH))
    assert "Searching the warehouse" in page.text
    assert "result" not in page.text

    outcome = await executor.perform(WaitAction(text="2  RESULTS", timeout_ms=5_000), page)

    result = outcome.result
    assert result.success
    assert result.wait is not None
    assert result.wait.condition_met is True
    assert (result.wait.timeout_ms, result.wait.capped) == (5_000, False)
    assert 0 < result.wait.waited_ms < 5_000
    assert not result.navigated
    assert "2 results" in outcome.observation.text
    assert outcome.verification.wait_condition_met is True
    assert outcome.verification.text_changed
    assert len(outcome.verification.elements_added) == 2
    assert outcome.verification.changes[-1] == (
        f"Waited {result.wait.waited_ms} ms until the page showed '2 RESULTS'"
    )


async def test_wait_for_text_already_on_the_page_returns_at_once(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("index.html"))

    result = await executor.execute(WaitAction(text="6 laptops", timeout_ms=5_000), page)

    assert result.success
    assert result.wait is not None
    assert result.wait.condition_met is True
    assert result.wait.waited_ms < 2_000


async def test_text_that_does_not_appear_is_a_failed_result_not_an_exception(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("index.html"))

    outcome = await executor.perform(WaitAction(text=NEVER_SHOWN, timeout_ms=300), page)

    result = outcome.result
    assert not result.success
    assert result.error is not None
    assert result.error.kind == "wait_timed_out"
    assert result.error.message == (
        f"Cannot wait: the page did not show {NEVER_SHOWN!r} within 300 ms."
    )
    assert not result.human_intervention_required
    assert result.wait is not None
    assert result.wait.condition_met is False
    assert result.wait.waited_ms >= 300
    assert outcome.verification.wait_condition_met is False
    assert outcome.verification.changes == ()
    with pytest.raises(WaitTimedOutError):
        result.raise_for_error()


async def test_wait_without_text_waits_the_whole_time(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url(SLOW_SEARCH))

    outcome = await executor.perform(WaitAction(timeout_ms=3_000), page)

    assert outcome.result.success
    assert outcome.result.wait is not None
    assert outcome.result.wait.condition_met is None
    assert outcome.result.wait.waited_ms >= 3_000
    assert outcome.verification.wait_condition_met is None
    assert "2 results" in outcome.observation.text


@pytest.mark.parametrize("text", [NEVER_SHOWN, None], ids=["for-text", "without-text"])
async def test_wait_is_cut_to_the_settings_maximum(
    settings: BrowserSettings, demo_server: DemoServer, text: str | None
) -> None:
    capped = settings.model_copy(update={"max_wait_ms": 400})
    async with BrowserSession(capped) as session:
        page = await open_page(session, demo_server.url("index.html"))
        result = await ActionExecutor(session).execute(
            WaitAction(text=text, timeout_ms=60_000), page
        )

    assert result.wait is not None
    assert (result.wait.timeout_ms, result.wait.capped) == (400, True)
    assert 400 <= result.wait.waited_ms < 10_000
    assert result.duration_ms < 10_000
    if text is None:
        assert result.success
    else:
        assert result.error is not None
        assert result.error.kind == "wait_timed_out"
        assert "within 400 ms" in result.error.message


async def test_wait_follows_a_navigation_the_page_starts_meanwhile(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("index.html"))
    target = demo_server.url("search.html?q=Ryzen")
    await session.page.evaluate(
        "(url) => { setTimeout(() => { window.location.href = url; }, 300); }", target
    )

    outcome = await executor.perform(WaitAction(text="2 results", timeout_ms=5_000), page)

    assert outcome.result.success
    assert outcome.result.navigated
    assert outcome.result.url_after == target
    assert outcome.verification.new_document


async def test_wait_is_refused_on_a_captcha_page(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("verify.html"))
    assert page.signals.likely_captcha

    result = await executor.execute(WaitAction(text="Order placed", timeout_ms=5_000), page)

    assert not result.success
    assert result.error is not None
    assert result.error.kind == "captcha_blocked"
    assert result.human_intervention_required
    assert result.wait is None
    assert result.duration_ms < 3_000
    with pytest.raises(CaptchaBlockedError):
        result.raise_for_error()


@pytest.mark.parametrize("text", [NEVER_SHOWN, None], ids=["for-text", "without-text"])
async def test_a_captcha_that_appears_during_the_wait_stops_it(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer, text: str | None
) -> None:
    page = await open_page(session, demo_server.url("index.html"))
    assert not page.signals.likely_captcha
    await session.page.evaluate(_ADD_CAPTCHA_LATER, 300)

    outcome = await executor.perform(WaitAction(text=text, timeout_ms=2_000), page)

    assert outcome.result.error is not None
    assert outcome.result.error.kind == "captcha_blocked"
    assert outcome.result.human_intervention_required
    assert outcome.observation.signals.likely_captcha


async def test_the_loop_hands_over_when_a_captcha_appears_during_a_wait(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    model = ScriptedDecisionModel(
        [
            ActDecision(action=WaitAction(timeout_ms=2_000), reason="let the page finish"),
            FinishDecision(answer="waited it out"),
        ]
    )
    async with BrowserSession(settings) as session:
        await session.navigate(demo_server.url("index.html"))
        await session.page.evaluate(_ADD_CAPTCHA_LATER, 300)
        run = await BrowserAgent(session, model).run("Read the catalog")

    # Whether the widget appeared before the first observation or during the wait, the run
    # stops for a human and the finish step is never asked for.
    assert run.status == "needs_human"
    assert "CAPTCHA" in run.reason
    assert run.answer is None
    assert len(model.calls) <= 1


async def test_the_loop_records_a_timed_out_wait_and_goes_on(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    model = ScriptedDecisionModel(
        [
            ActDecision(
                action=WaitAction(text=NEVER_SHOWN, timeout_ms=300), reason="wait for the text"
            ),
            FinishDecision(answer="the text did not appear"),
        ]
    )
    async with BrowserSession(settings) as session:
        run = await BrowserAgent(session, model).run(
            "Read the catalog", start_url=demo_server.url("index.html")
        )

    assert run.status == "finished"
    waited, finished = run.steps
    assert waited.failed
    assert waited.error is not None
    assert waited.error.startswith("wait_timed_out: Cannot wait: the page did not show")
    assert not finished.failed
    assert model.calls[1].history == (waited,)
