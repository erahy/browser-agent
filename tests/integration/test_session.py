import asyncio
import socket
from collections.abc import Iterator

import pytest
from playwright.async_api import Browser, Page

from browser_agent.browser import BrowserSession, DialogEvent, PageErrorEvent
from browser_agent.config import BrowserSettings
from browser_agent.demo_server import DemoServer
from browser_agent.errors import (
    NavigationFailedError,
    NavigationTimeoutError,
    SessionNotStartedError,
)

pytestmark = pytest.mark.browser


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port


@pytest.fixture
def silent_port() -> Iterator[int]:
    """A port that accepts TCP connections but never answers HTTP requests."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(8)
        yield sock.getsockname()[1]


async def test_closes_everything_when_body_raises(settings: BrowserSettings) -> None:
    session = BrowserSession(settings)
    opened: list[tuple[Page, Browser]] = []

    async def failing_task() -> None:
        async with session:
            browser = session.page.context.browser
            assert browser is not None
            assert browser.is_connected()
            opened.append((session.page, browser))
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await failing_task()

    [(page, browser)] = opened
    assert page.is_closed()
    assert not browser.is_connected()
    assert session.is_started is False
    with pytest.raises(SessionNotStartedError):
        _ = session.page


async def test_applies_viewport_and_can_restart(settings: BrowserSettings) -> None:
    session = BrowserSession(settings)
    for _ in range(2):
        async with session:
            assert session.page.viewport_size == settings.viewport


async def test_navigation_success(session: BrowserSession, demo_server: DemoServer) -> None:
    result = await session.navigate(demo_server.url("index.html"))

    assert result.status == 200
    assert result.status_text == "OK"
    assert not result.is_http_error
    assert result.url == demo_server.url("index.html")
    assert result.elapsed_ms >= 0
    assert await session.page.title() == "Catalog - Laptop Shop (demo)"


async def test_http_error_status_is_captured(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    result = await session.navigate(demo_server.url("no-such-page.html"))

    assert result.status == 404
    assert result.is_http_error


async def test_closed_port_raises_navigation_failed(session: BrowserSession) -> None:
    url = f"http://127.0.0.1:{_unused_port()}/"

    with pytest.raises(NavigationFailedError) as info:
        await session.navigate(url)

    assert info.value.url == url
    assert info.value.error_code == "ERR_CONNECTION_REFUSED"
    assert session.is_started


async def test_unresponsive_server_raises_navigation_timeout(
    settings: BrowserSettings, silent_port: int
) -> None:
    fast = settings.model_copy(update={"navigation_timeout_ms": 1_000})
    async with BrowserSession(fast) as session:
        with pytest.raises(NavigationTimeoutError) as info:
            await session.navigate(f"http://127.0.0.1:{silent_port}/")
    assert info.value.timeout_ms == 1_000


async def test_alert_on_load_is_recorded_and_dismissed(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    result = await session.navigate(demo_server.url("alert.html"))

    assert result.status == 200
    assert await session.page.text_content("#load-status") == "Page loaded after the alert closed."
    dialogs = [event for event in session.events if isinstance(event, DialogEvent)]
    assert len(dialogs) == 1
    assert dialogs[0].dialog_type == "alert"
    assert dialogs[0].message == "Welcome back! Your saved searches were updated."
    assert dialogs[0].response == "dismissed"
    assert dialogs[0].page_url == demo_server.url("alert.html")


async def test_confirm_is_dismissed_not_accepted(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    await session.navigate(demo_server.url("alert.html"))
    await session.page.click("#delete-search")

    assert await session.page.text_content("#delete-status") == "Delete cancelled."
    assert [e.dialog_type for e in session.events if isinstance(e, DialogEvent)] == [
        "alert",
        "confirm",
    ]


async def test_uncaught_page_error_is_recorded(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    await session.navigate(demo_server.url("index.html"))
    await session.page.evaluate("setTimeout(() => { throw new Error('demo failure'); }, 0)")

    errors: list[PageErrorEvent] = []
    for _ in range(50):
        errors = [event for event in session.events if isinstance(event, PageErrorEvent)]
        if errors:
            break
        await asyncio.sleep(0.05)

    assert len(errors) == 1
    assert "demo failure" in errors[0].message


async def test_screenshot_is_written_to_session_artifacts(
    session: BrowserSession, demo_server: DemoServer
) -> None:
    await session.navigate(demo_server.url("index.html"))

    first = await session.screenshot("catalog page")
    second = await session.screenshot("catalog/full", full_page=True)

    assert first.parent == session.artifacts_dir / "screenshots"
    assert first.name == "001-catalog-page.png"
    assert second.name == "002-catalog-full.png"
    for path in (first, second):
        assert path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
