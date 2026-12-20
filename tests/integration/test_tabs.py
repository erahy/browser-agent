"""Actions that open and close browser tabs, on a small site made for these tests."""

import asyncio
import time

import pytest
from playwright.async_api import Route

from browser_agent.actions import (
    Action,
    ActionExecutor,
    ActionOutcome,
    ClickAction,
    GoBackAction,
    PressAction,
    SubmitAction,
    WaitAction,
)
from browser_agent.agent import BrowserAgent
from browser_agent.browser import BrowserSession
from browser_agent.config import BrowserSettings
from browser_agent.decision import ActDecision, FinishDecision, ScriptedDecisionModel
from browser_agent.errors import ActionNavigationError, ActionTimeoutError
from browser_agent.observation import PageObservation, observe_page

pytestmark = pytest.mark.browser

SITE = "http://tabs.test"
PAGES = {
    "/": """<title>List</title><h1>Offers</h1>
        <a target="_blank" href="/offer">Offer</a>
        <a target="_blank" rel="noopener" href="/slow">Slow offer</a>
        <a target="_blank" href="/hangs">Hanging offer</a>
        <a target="_blank" href="/refused">Refused offer</a>
        <a target="_blank" href="/missing">Missing offer</a>
        <a target="_blank" href="/file">Download</a>
        <a target="_blank" href="/login">Sign in</a>
        <button onclick="window.open('').document.write('<p>Written by the opener</p>')">
            Blank</button>
        <button onclick="document.getElementById('note').textContent = 'stayed'">Stay</button>
        <button onclick="setTimeout(() => window.open('/offer'), 300)">Later</button>
        <form target="_blank" action="/offer"><label>Code <input name="code"></label></form>
        <p id="note"></p>""",
    "/offer": """<title>Offer</title><h1>The offer</h1><a href="/terms">Terms</a>
        <button onclick="window.close()">Close window</button>""",
    "/slow": "<title>Slow</title><h1>Slow offer loaded</h1>",
    "/terms": "<title>Terms</title><h1>The terms</h1>",
    "/login": "<title>Sign in</title><label>Password <input type='password'></label>",
}


async def serve(route: Route) -> None:
    path = route.request.url.removeprefix(SITE).split("?")[0]
    if path == "/slow":
        await asyncio.sleep(0.5)
    if path == "/hangs":
        return
    if path == "/refused":
        await route.abort("connectionrefused")
    elif path == "/file":
        await route.fulfill(
            body="data",
            headers={"Content-Disposition": "attachment; filename=offer.txt"},
        )
    elif path in PAGES:
        await route.fulfill(body=PAGES[path], content_type="text/html")
    else:
        await route.fulfill(status=404, body="<h1>Not found</h1>", content_type="text/html")


@pytest.fixture
async def start(session: BrowserSession) -> PageObservation:
    await session.page.context.route("**/*", serve)
    await session.navigate(SITE + "/")
    return await observe_page(session.page)


@pytest.fixture
def executor(session: BrowserSession) -> ActionExecutor:
    return ActionExecutor(session)


def id_of(page: PageObservation, name: str) -> str:
    [agent_id] = [element.agent_id for element in page.elements if element.name == name]
    return agent_id


async def click(executor: ActionExecutor, page: PageObservation, name: str) -> ActionOutcome:
    return await executor.perform(ClickAction(agent_id=id_of(page, name)), page)


async def test_a_link_to_a_new_tab_is_followed(
    session: BrowserSession, executor: ActionExecutor, start: PageObservation
) -> None:
    opened = await click(executor, start, "Offer")

    assert opened.result.success
    assert opened.result.tab == "opened"
    assert opened.result.url_before == f"{SITE}/"
    assert opened.result.url_after == session.page.url == f"{SITE}/offer"
    assert opened.result.http_status == 200
    assert opened.observation.title == "Offer"
    assert opened.verification.changes[0] == (
        "Opened in a new tab, now the current page; go_back returns from it"
    )
    assert opened.verification.new_document


async def test_a_tab_whose_server_is_slow_is_waited_for(
    executor: ActionExecutor, start: PageObservation
) -> None:
    opened = await click(executor, start, "Slow offer")
    assert opened.result.tab == "opened"
    assert "Slow offer loaded" in opened.observation.text


@pytest.mark.parametrize("how", ["submit", "enter"])
async def test_a_form_that_targets_a_new_tab_is_followed(
    executor: ActionExecutor, start: PageObservation, how: str
) -> None:
    field = id_of(start, "Code")
    action: Action = (
        SubmitAction(agent_id=field)
        if how == "submit"
        else PressAction(agent_id=field, key="Enter")
    )
    opened = await executor.perform(action, start)
    assert opened.result.tab == "opened"
    assert opened.result.url_after == f"{SITE}/offer?code="


async def test_a_blank_tab_written_by_its_opener_is_followed(
    executor: ActionExecutor, start: PageObservation
) -> None:
    opened = await click(executor, start, "Blank")
    assert opened.result.tab == "opened"
    assert opened.result.http_status is None
    assert "Written by the opener" in opened.observation.text


async def test_go_back_uses_the_tab_history_then_closes_the_tab(
    session: BrowserSession, executor: ActionExecutor, start: PageObservation
) -> None:
    offer = await click(executor, start, "Offer")
    terms = await click(executor, offer.observation, "Terms")
    assert terms.result.tab is None

    back = await executor.perform(GoBackAction(), terms.observation)
    assert (back.result.tab, back.result.url_after) == (None, f"{SITE}/offer")

    closed = await executor.perform(GoBackAction(), back.observation)
    assert (closed.result.tab, closed.result.url_after) == ("closed", f"{SITE}/")
    assert closed.verification.changes[0] == (
        "The tab was closed; back on the page it was opened from"
    )
    assert not any("new document" in change for change in closed.verification.changes)
    assert len(session.page.context.pages) == 1
    # The first page was never reloaded, so its element ids are still the ones in ``start``.
    again = await click(executor, start, "Offer")
    assert again.result.tab == "opened"


async def test_go_back_on_the_only_tab_does_not_close_it(
    session: BrowserSession, executor: ActionExecutor
) -> None:
    page = await observe_page(session.page)
    back = await executor.perform(GoBackAction(), page)
    assert back.result.success
    assert back.result.tab is None
    assert not session.page.is_closed()


async def test_a_tab_that_closes_itself_returns_to_its_opener(
    session: BrowserSession, executor: ActionExecutor, start: PageObservation
) -> None:
    offer = await click(executor, start, "Offer")
    closed = await click(executor, offer.observation, "Close window")
    assert closed.result.success
    assert closed.result.tab == "closed"
    assert closed.result.url_after == session.page.url == f"{SITE}/"
    assert closed.observation.title == "List"


async def test_an_http_error_in_a_new_tab_is_reported_as_data(
    executor: ActionExecutor, start: PageObservation
) -> None:
    opened = await click(executor, start, "Missing offer")
    assert (opened.result.tab, opened.result.http_status) == ("opened", 404)


async def test_a_new_tab_that_cannot_load_is_a_navigation_error(
    session: BrowserSession, executor: ActionExecutor, start: PageObservation
) -> None:
    with pytest.raises(ActionNavigationError) as raised:
        await click(executor, start, "Refused offer")
    assert raised.value.error_code == "ERR_CONNECTION_REFUSED"
    assert raised.value.url == f"{SITE}/refused"
    assert session.page.url == f"{SITE}/"


async def test_a_new_tab_that_never_answers_times_out_on_the_old_page(
    settings: BrowserSettings,
) -> None:
    short = settings.model_copy(update={"navigation_timeout_ms": 500})
    async with BrowserSession(short) as session:
        await session.page.context.route("**/*", serve)
        await session.navigate(SITE + "/")
        page = await observe_page(session.page)
        with pytest.raises(ActionTimeoutError):
            await click(ActionExecutor(session), page, "Hanging offer")
        assert session.page.url == f"{SITE}/"


async def test_a_download_link_leaves_the_session_on_its_page(
    session: BrowserSession, executor: ActionExecutor, start: PageObservation
) -> None:
    started = time.perf_counter()
    outcome = await click(executor, start, "Download")
    assert outcome.result.success
    assert outcome.result.tab is None
    assert outcome.observation.title == "List"
    assert time.perf_counter() - started < session.settings.navigation_timeout_ms / 1000


async def test_a_click_without_a_tab_changes_nothing_about_tabs(
    executor: ActionExecutor, start: PageObservation
) -> None:
    outcome = await click(executor, start, "Stay")
    assert outcome.result.tab is None
    assert "stayed" in outcome.observation.text


async def test_a_tab_the_page_opens_on_its_own_is_not_followed(
    session: BrowserSession, executor: ActionExecutor, start: PageObservation
) -> None:
    later = await click(executor, start, "Later")
    waited = await executor.perform(WaitAction(timeout_ms=1_000), later.observation)
    assert len(session.page.context.pages) == 2
    assert waited.result.tab is None
    assert session.page.url == f"{SITE}/"


async def test_the_loop_works_across_tabs(session: BrowserSession, start: PageObservation) -> None:
    def act(action: Action) -> ActDecision:
        return ActDecision(action=action, reason="scripted")

    model = ScriptedDecisionModel(
        [
            act(ClickAction(agent_id=id_of(start, "Offer"))),
            act(GoBackAction()),
            act(ClickAction(agent_id=id_of(start, "Slow offer"))),
            FinishDecision(answer="read both"),
        ]
    )
    run = await BrowserAgent(session, model).run("Read both offers")
    assert run.status == "finished"
    assert [step.url for step in run.steps[:3]] == [f"{SITE}/offer", f"{SITE}/", f"{SITE}/slow"]
    assert run.final_url == f"{SITE}/slow"


async def test_a_login_form_in_a_new_tab_still_stops_the_run(
    session: BrowserSession, start: PageObservation
) -> None:
    click_sign_in = ActDecision(
        action=ClickAction(agent_id=id_of(start, "Sign in")), reason="scripted"
    )
    run = await BrowserAgent(session, ScriptedDecisionModel([click_sign_in])).run("Read my orders")
    assert run.status == "needs_human"
    assert run.final_url == f"{SITE}/login"
