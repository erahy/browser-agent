import socket
from collections.abc import Callable

import pytest

from browser_agent.actions import (
    ActionExecutor,
    CheckAction,
    ClickAction,
    FillAction,
    GoBackAction,
    NavigateAction,
    PressAction,
    ScrollAction,
    SelectAction,
    SubmitAction,
    UncheckAction,
)
from browser_agent.browser import BrowserSession
from browser_agent.config import BrowserSettings
from browser_agent.demo_server import DemoServer
from browser_agent.errors import (
    ActionNavigationError,
    ActionTimeoutError,
    CaptchaBlockedError,
    ElementDisabledError,
    ElementNotFoundError,
    StaleObservationError,
)
from browser_agent.observation import InteractiveElement, PageObservation, observe_page

pytestmark = pytest.mark.browser


@pytest.fixture
def executor(session: BrowserSession) -> ActionExecutor:
    return ActionExecutor(session)


def find(
    observation: PageObservation, predicate: Callable[[InteractiveElement], bool]
) -> InteractiveElement:
    matches = [el for el in observation.elements if predicate(el)]
    assert len(matches) == 1, f"expected one match, got {[el.agent_id for el in matches]}"
    return matches[0]


def named(name: str) -> Callable[[InteractiveElement], bool]:
    return lambda el: el.name == name


def labelled(label: str) -> Callable[[InteractiveElement], bool]:
    return lambda el: el.label == label


async def open_page(session: BrowserSession, url: str) -> PageObservation:
    await session.navigate(url)
    return await observe_page(session.page)


async def test_fill_select_and_submit_search_form(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("search.html"))
    keywords = find(page, labelled("Keywords"))
    brand = find(page, labelled("Brand"))

    filled = await executor.perform(FillAction(agent_id=keywords.agent_id, text="lumen"), page)
    assert filled.result.success
    assert filled.result.navigated is False
    assert filled.verification.target is not None
    assert filled.verification.target.value_matches is True
    assert filled.verification.values_changed == (keywords.agent_id,)

    selected = await executor.perform(
        SelectAction(agent_id=brand.agent_id, label="Brightline"), filled.observation
    )
    assert selected.result.selected_option is not None
    assert selected.result.selected_option.value == "Brightline"
    assert selected.verification.target is not None
    assert selected.verification.target.value_after == "Brightline"
    assert selected.verification.target.value_matches is True

    submitted = await executor.perform(
        SubmitAction(agent_id=keywords.agent_id), selected.observation
    )

    assert submitted.result.success
    assert submitted.result.navigated
    assert submitted.result.http_status == 200
    assert "q=lumen" in submitted.result.url_after
    assert "brand=Brightline" in submitted.result.url_after
    assert submitted.verification.new_document
    assert submitted.verification.url_changed
    assert submitted.verification.target is None
    assert "2 results" in submitted.observation.text
    results = [
        el.name for el in submitted.observation.elements if el.href and "/laptops/" in el.href
    ]
    assert results == ["Lumen 13", "Lumen 15 Studio"]


async def test_press_enter_submits_and_search_button_click(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("search.html"))
    keywords = find(page, labelled("Keywords"))
    await executor.execute(FillAction(agent_id=keywords.agent_id, text="pico"), page)

    pressed = await executor.perform(PressAction(agent_id=keywords.agent_id, key="Enter"), page)

    assert pressed.result.navigated
    assert "q=pico" in pressed.result.url_after
    assert "1 result" in pressed.observation.text

    in_stock = find(pressed.observation, labelled("In stock only"))
    checked = await executor.perform(CheckAction(agent_id=in_stock.agent_id), pressed.observation)
    button = find(checked.observation, lambda el: el.name == "Search" and el.role == "button")
    clicked = await executor.perform(ClickAction(agent_id=button.agent_id), checked.observation)

    assert "in_stock=1" in clicked.result.url_after
    assert "0 results" in clicked.observation.text


async def test_check_targets_only_one_of_the_same_named_checkboxes(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("index.html"))
    boxes = [el for el in page.elements if el.input_type == "checkbox"]
    assert len(boxes) == 6
    third = boxes[2]

    checked = await executor.perform(CheckAction(agent_id=third.agent_id), page)

    assert checked.result.success
    assert checked.verification.checked_changed == (third.agent_id,)
    assert checked.verification.target is not None
    assert checked.verification.target.checked_before is False
    assert checked.verification.target.checked_matches is True
    after_boxes = [el for el in checked.observation.elements if el.input_type == "checkbox"]
    assert [el.checked for el in after_boxes] == [False, False, True, False, False, False]
    assert await session.page.is_checked("input[value=lumen-13]")
    clear = find(checked.observation, named("Clear comparison"))
    assert checked.verification.elements_added == (clear.agent_id,)
    assert "1 selected" in checked.observation.text

    unchecked = await executor.perform(UncheckAction(agent_id=third.agent_id), checked.observation)

    assert unchecked.verification.checked_changed == (third.agent_id,)
    assert unchecked.verification.target is not None
    assert unchecked.verification.target.checked_matches is True
    assert unchecked.verification.elements_removed == (clear.agent_id,)


async def test_add_to_cart_shows_confirmation(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("laptops/aero-14.html"))
    quantity = find(page, labelled("Quantity"))
    filled = await executor.perform(FillAction(agent_id=quantity.agent_id, text="2"), page)
    add = find(filled.observation, named("Add to cart"))

    clicked = await executor.perform(ClickAction(agent_id=add.agent_id), filled.observation)

    assert clicked.result.success
    assert clicked.result.navigated is False
    assert clicked.result.url_after == clicked.result.url_before
    assert clicked.verification.text_changed
    assert clicked.verification.new_document is False
    assert "Visible page text changed" in clicked.verification.changes
    assert "Added 2 to cart." in clicked.observation.text


async def test_disabled_element_is_reported_not_clicked(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("laptops/lumen-13.html"))
    add = find(page, named("Add to cart"))
    assert add.enabled is False

    outcome = await executor.perform(ClickAction(agent_id=add.agent_id), page)

    assert outcome.result.success is False
    assert outcome.result.error is not None
    assert outcome.result.error.kind == "element_disabled"
    assert outcome.result.error.agent_id == add.agent_id
    assert outcome.result.duration_ms < 2_000
    assert outcome.verification.page_changed is False
    with pytest.raises(ElementDisabledError):
        outcome.result.raise_for_error()


async def test_hidden_element_is_reported(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    await session.navigate(demo_server.url("index.html"))
    page = await observe_page(session.page, include_hidden=True)
    clear = find(page, named("Clear comparison"))
    assert clear.visible is False

    result = await executor.execute(ClickAction(agent_id=clear.agent_id), page)

    assert result.error is not None
    assert result.error.kind == "element_not_visible"


async def test_stale_id_after_navigation_is_a_typed_failure(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    catalog = await open_page(session, demo_server.url("index.html"))
    nav_link = find(catalog, named("Catalog"))
    link = find(catalog, named("Aero 14"))

    followed = await executor.perform(ClickAction(agent_id=link.agent_id), catalog)
    assert followed.result.navigated
    assert followed.result.url_after == demo_server.url("laptops/aero-14.html")
    assert followed.verification.new_document

    # The detail page was observed too, so the same id exists again, on a different document.
    assert followed.observation.element(nav_link.agent_id) is not None
    result = await executor.execute(ClickAction(agent_id=nav_link.agent_id), catalog)

    assert result.error is not None
    assert result.error.kind == "stale_observation"
    with pytest.raises(StaleObservationError) as info:
        result.raise_for_error()
    assert isinstance(info.value, ElementNotFoundError)
    assert info.value.agent_id == nav_link.agent_id


async def test_removed_element_is_not_found(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("index.html"))
    compare = find(page, named("Compare selected"))
    await session.page.evaluate("document.getElementById('compare-button').remove()")

    result = await executor.execute(ClickAction(agent_id=compare.agent_id), page)

    assert result.error is not None
    assert result.error.kind == "element_not_found"


async def test_select_by_value_and_missing_option(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("search.html"))
    brand = find(page, labelled("Brand"))

    selected = await executor.perform(
        SelectAction(agent_id=brand.agent_id, value="Fieldcraft"), page
    )
    assert selected.result.selected_option is not None
    assert selected.result.selected_option.label == "Fieldcraft"
    assert selected.verification.target is not None
    assert selected.verification.target.value_before == "Any brand"
    assert selected.verification.target.value_matches is True

    missing = await executor.execute(
        SelectAction(agent_id=brand.agent_id, label="Contoso"), selected.observation
    )
    assert missing.error is not None
    assert missing.error.kind == "option_not_found"

    keywords = find(page, labelled("Keywords"))
    wrong = await executor.execute(SelectAction(agent_id=keywords.agent_id, value="x"), page)
    assert wrong.error is not None
    assert wrong.error.kind == "unsupported_element"


async def test_unsupported_and_rejected_input(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("search.html"))
    in_stock = find(page, labelled("In stock only"))
    max_price = find(page, labelled("Max price"))
    keywords = find(page, labelled("Keywords"))

    on_checkbox = await executor.execute(FillAction(agent_id=in_stock.agent_id, text="x"), page)
    assert on_checkbox.error is not None
    assert on_checkbox.error.kind == "unsupported_element"

    not_a_number = await executor.execute(
        FillAction(agent_id=max_price.agent_id, text="cheap"), page
    )
    assert not_a_number.error is not None
    assert not_a_number.error.kind == "invalid_action"

    bad_key = await executor.execute(PressAction(agent_id=keywords.agent_id, key="Hyper"), page)
    assert bad_key.error is not None
    assert bad_key.error.kind == "invalid_action"


async def test_scroll_page_and_element(settings: BrowserSettings, demo_server: DemoServer) -> None:
    small = settings.model_copy(update={"viewport_width": 480, "viewport_height": 240})
    async with BrowserSession(small) as session:
        executor = ActionExecutor(session)
        page = await open_page(session, demo_server.url("index.html"))

        up = await executor.perform(ScrollAction(direction="up"), page)
        assert up.result.success
        assert up.verification.scrolled is False

        down = await executor.perform(ScrollAction(direction="down", amount=200), page)
        assert down.result.scroll is not None
        assert down.result.scroll.before.y == 0
        assert down.result.scroll.after.y == 200
        assert down.verification.scrolled is True
        assert await session.page.evaluate("window.scrollY") == 200

        await session.page.evaluate(
            """() => {
                const box = document.createElement("div");
                box.id = "notes";
                box.tabIndex = 0;
                box.style.cssText = "height: 40px; overflow: auto";
                box.innerHTML = "<p style='height: 400px'>Long notes</p>";
                document.querySelector("main").prepend(box);
            }"""
        )
        with_box = await observe_page(session.page, include_hidden=True)
        box = find(with_box, named("Long notes"))
        inner = await executor.perform(
            ScrollAction(agent_id=box.agent_id, amount=100), with_box, include_hidden=True
        )
        assert inner.result.scroll is not None
        assert inner.result.scroll.after.y == 100
        assert await session.page.evaluate("document.getElementById('notes').scrollTop") == 100


async def test_sensitive_field_needs_explicit_permission(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("account.html"))
    password = find(page, labelled("Password"))

    blocked = await executor.perform(
        FillAction(agent_id=password.agent_id, text="not-a-real-secret"), page
    )

    assert blocked.result.success is False
    assert blocked.result.error is not None
    assert blocked.result.error.kind == "sensitive_input_blocked"
    assert blocked.result.human_intervention_required
    assert await session.page.input_value("#password") == ""

    trusted = ActionExecutor(session, allow_sensitive_input=True)
    allowed = await trusted.perform(
        FillAction(agent_id=password.agent_id, text="not-a-real-secret"), page
    )
    assert allowed.result.success
    assert allowed.verification.target is not None
    assert allowed.verification.target.value_masked
    assert allowed.verification.target.value_matches is None
    assert "not-a-real-secret" not in allowed.verification.model_dump_json()


async def test_captcha_is_handed_to_a_human(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("verify.html"))
    button = find(page, named("Continue"))

    for action in (ClickAction(agent_id=button.agent_id), SubmitAction(agent_id=button.agent_id)):
        result = await executor.execute(action, page)
        assert result.error is not None
        assert result.error.kind == "captcha_blocked"
        assert result.human_intervention_required
        assert result.navigated is False
        with pytest.raises(CaptchaBlockedError):
            result.raise_for_error()
    assert session.page.url == demo_server.url("verify.html")


async def test_dialog_opened_by_action_is_reported(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("alert.html"))
    delete = find(page, named("Delete saved search"))

    outcome = await executor.perform(ClickAction(agent_id=delete.agent_id), page)

    assert [d.dialog_type for d in outcome.result.dialogs] == ["confirm"]
    assert outcome.result.dialogs[0].response == "dismissed"
    assert outcome.verification.new_dialogs == 1
    assert "Delete cancelled." in outcome.observation.text


async def test_navigate_and_go_back(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    page = await open_page(session, demo_server.url("index.html"))

    missing = await executor.perform(NavigateAction(url=demo_server.url("nope.html")), page)
    assert missing.result.success
    assert missing.result.http_status == 404

    back = await executor.perform(GoBackAction(), missing.observation)
    assert back.result.navigated
    assert back.result.url_after == demo_server.url("index.html")
    assert back.verification.new_document


async def test_failed_navigation_from_click_raises(
    session: BrowserSession, executor: ActionExecutor, demo_server: DemoServer
) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    await session.navigate(demo_server.url("index.html"))
    await session.page.evaluate(
        f"""() => {{
            const link = document.createElement("a");
            link.href = "http://127.0.0.1:{port}/";
            link.textContent = "Closed port";
            document.querySelector("main").append(link);
        }}"""
    )
    page = await observe_page(session.page)
    link = find(page, named("Closed port"))

    with pytest.raises(ActionNavigationError) as info:
        await executor.execute(ClickAction(agent_id=link.agent_id), page)

    assert info.value.error_code == "ERR_CONNECTION_REFUSED"
    assert info.value.agent_id == link.agent_id


async def test_covered_element_times_out(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    fast = settings.model_copy(update={"action_timeout_ms": 500})
    async with BrowserSession(fast) as session:
        executor = ActionExecutor(session)
        page = await open_page(session, demo_server.url("laptops/aero-14.html"))
        add = find(page, named("Add to cart"))
        await session.page.evaluate(
            """() => {
                const overlay = document.createElement("div");
                overlay.style.cssText = "position: fixed; inset: 0; background: white";
                document.body.append(overlay);
            }"""
        )

        with pytest.raises(ActionTimeoutError) as info:
            await executor.execute(ClickAction(agent_id=add.agent_id), page)

    assert info.value.timeout_ms == 500
    assert info.value.action_kind == "click"
