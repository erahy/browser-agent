import pytest

from browser_agent.browser import BrowserSession
from browser_agent.demo_server import DemoServer
from browser_agent.observation import AGENT_ID_ATTRIBUTE, observe_page

pytestmark = pytest.mark.browser

LAPTOP_NAMES = [
    "Aero 14",
    "Aero 16 Pro",
    "Lumen 13",
    "Lumen 15 Studio",
    "Terra 14 Rugged",
    "Pico 12",
]


async def test_catalog_observation(session: BrowserSession, demo_server: DemoServer) -> None:
    await session.navigate(demo_server.url("index.html"))

    observation = await observe_page(session.page)

    assert observation.url == demo_server.url("index.html")
    assert observation.title == "Catalog - Laptop Shop (demo)"
    assert "Lumen 15 Studio" in observation.text
    assert "$1,299" in observation.text

    links = [el for el in observation.elements if el.role == "link"]
    assert [el.name for el in links if el.href and "/laptops/" in el.href] == LAPTOP_NAMES

    compare_boxes = [el for el in observation.elements if el.input_type == "checkbox"]
    assert len(compare_boxes) == 6
    assert all(el.checked is False and el.label == "Compare" for el in compare_boxes)

    compare_button = next(el for el in observation.elements if el.name == "Compare selected")
    assert compare_button.role == "button"
    assert compare_button.enabled is False

    assert all(el.visible for el in observation.elements)
    assert not any(el.name == "Clear comparison" for el in observation.elements)
    assert observation.signals.has_password_field is False
    assert observation.signals.likely_captcha is False


async def test_ids_are_unique_stamped_and_in_document_order(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    await session.navigate(demo_server.url("index.html"))

    observation = await observe_page(session.page)

    ids = [el.agent_id for el in observation.elements]
    assert len(ids) == len(set(ids))
    for element in observation.elements:
        handle = await session.page.query_selector(element.selector)
        assert handle is not None
        assert await handle.get_attribute(AGENT_ID_ATTRIBUTE) == element.agent_id
    positions = await session.page.evaluate(
        """(attr) => {
            const all = Array.from(document.querySelectorAll(`[${attr}]`));
            return all.map((el) => el.getAttribute(attr));
        }""",
        AGENT_ID_ATTRIBUTE,
    )
    assert [p for p in positions if p in set(ids)] == ids


async def test_ids_are_stable_across_observations(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    await session.navigate(demo_server.url("index.html"))

    first = await observe_page(session.page)
    await session.page.check("input[value=lumen-13]")
    await session.page.check("input[value=pico-12]")
    second = await observe_page(session.page)

    first_ids = {el.agent_id: (el.tag, el.name, el.href) for el in first.elements}
    second_ids = {el.agent_id: (el.tag, el.name, el.href) for el in second.elements}
    assert first_ids.items() <= second_ids.items()

    assert first.document_id == second.document_id
    await session.page.reload()
    reloaded = await observe_page(session.page)
    assert reloaded.document_id != first.document_id

    clear = next(el for el in second.elements if el.name == "Clear comparison")
    assert clear.agent_id not in first_ids
    assert next(el for el in second.elements if el.name == "Compare selected").enabled


async def test_new_elements_get_fresh_ids_and_clones_are_renumbered(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    await session.navigate(demo_server.url("index.html"))
    first = await observe_page(session.page)

    await session.page.evaluate(
        """() => {
            const link = document.querySelector("#catalog a");
            link.parentElement.appendChild(link.cloneNode(true));
        }"""
    )
    second = await observe_page(session.page)

    ids = [el.agent_id for el in second.elements]
    assert len(ids) == len(set(ids))
    assert len(second.elements) == len(first.elements) + 1
    assert {el.agent_id for el in first.elements} < set(ids)


async def test_element_bound_and_hidden_elements(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    await session.navigate(demo_server.url("index.html"))

    limited = await observe_page(session.page, max_elements=3, max_text_chars=20)
    assert len(limited.elements) == 3
    assert limited.elements_truncated
    assert limited.interactive_visible > 3
    assert len(limited.text) == 20
    assert limited.text_truncated

    with_hidden = await observe_page(session.page, include_hidden=True)
    hidden = [el for el in with_hidden.elements if not el.visible]
    assert [el.name for el in hidden] == ["Clear comparison"]
    assert with_hidden.interactive_total == len(with_hidden.elements)


async def test_password_values_are_masked(session: BrowserSession, demo_server: DemoServer) -> None:
    await session.navigate(demo_server.url("account.html"))
    await session.page.fill("#email", "shopper@example.test")
    await session.page.fill("#password", "correct-horse-battery")

    observation = await observe_page(session.page)

    email = next(el for el in observation.elements if el.input_type == "email")
    password = next(el for el in observation.elements if el.input_type == "password")
    assert email.value == "shopper@example.test"
    assert email.label == "Email"
    assert password.value_masked is True
    assert password.value == "********"
    assert password.label == "Password"
    assert "correct-horse-battery" not in observation.model_dump_json()


async def test_login_wall_signal(session: BrowserSession, demo_server: DemoServer) -> None:
    await session.navigate(demo_server.url("account.html"))

    observation = await observe_page(session.page)

    assert observation.signals.has_password_field is True
    assert observation.signals.likely_login_wall is True
    assert observation.signals.likely_captcha is False


async def test_captcha_signal(session: BrowserSession, demo_server: DemoServer) -> None:
    await session.navigate(demo_server.url("verify.html"))

    observation = await observe_page(session.page)

    assert observation.signals.likely_captcha is True
    assert "element:.g-recaptcha" in observation.signals.captcha_markers
    assert observation.signals.has_password_field is False


async def test_search_page_form_controls(session: BrowserSession, demo_server: DemoServer) -> None:
    await session.navigate(demo_server.url("search.html?brand=Fieldcraft&max_price=600"))

    observation = await observe_page(session.page)

    by_label = {el.label: el for el in observation.elements if el.label}
    assert by_label["Keywords"].role == "searchbox"
    assert by_label["Keywords"].placeholder == "Model or processor"
    assert by_label["Brand"].role == "combobox"
    assert by_label["Brand"].value == "Fieldcraft"
    assert by_label["Max price"].value == "600"
    assert "1 result" in observation.text
    assert [el.name for el in observation.elements if el.href and "/laptops/" in el.href] == [
        "Pico 12"
    ]
