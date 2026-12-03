import logging
import re
import time
import uuid
from collections.abc import Awaitable
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Self

from playwright.async_api import (
    Browser,
    BrowserContext,
    Dialog,
    Page,
    Playwright,
    WebError,
    async_playwright,
)
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from browser_agent.browser.events import BrowserEvent, DialogEvent, PageErrorEvent
from browser_agent.browser.navigation import NavigationResult, WaitUntil, net_error_code
from browser_agent.config import BrowserSettings
from browser_agent.errors import (
    BrowserError,
    BrowserLaunchError,
    NavigationFailedError,
    NavigationTimeoutError,
    ScreenshotError,
    SessionNotStartedError,
)

logger = logging.getLogger(__name__)

_UNSAFE_FILENAME_CHARS = re.compile(r"[^A-Za-z0-9_-]+")


class BrowserSession:
    """One Chromium browser, context and page, closed on exit even when the body raises.

    Unexpected JavaScript dialogs are answered automatically (dismissed, except
    ``beforeunload`` which is accepted so navigations are not blocked) and recorded
    in :attr:`events`, together with uncaught page errors.
    """

    def __init__(self, settings: BrowserSettings | None = None, *, session_id: str | None = None):
        self.settings = settings if settings is not None else BrowserSettings()
        self.session_id = session_id if session_id is not None else _new_session_id()
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._events: list[BrowserEvent] = []
        self._screenshot_count = 0

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()

    @property
    def artifacts_dir(self) -> Path:
        return self.settings.artifacts_dir / self.session_id

    @property
    def events(self) -> tuple[BrowserEvent, ...]:
        return tuple(self._events)

    @property
    def is_started(self) -> bool:
        return self._page is not None

    @property
    def page(self) -> Page:
        if self._page is None:
            raise SessionNotStartedError("The browser session is not started.")
        return self._page

    async def start(self) -> None:
        if self._playwright is not None:
            raise BrowserError("The browser session is already started.")
        try:
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(headless=self.settings.headless)
            self._context = await self._browser.new_context(viewport=self.settings.viewport)
            self._context.set_default_timeout(self.settings.action_timeout_ms)
            self._context.set_default_navigation_timeout(self.settings.navigation_timeout_ms)
            self._context.on("dialog", self._on_dialog)
            self._context.on("weberror", self._on_web_error)
            self._page = await self._context.new_page()
        except PlaywrightError as exc:
            await self.close()
            raise BrowserLaunchError(f"Could not start Chromium: {_first_line(exc)}") from exc
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        context, browser, playwright = self._context, self._browser, self._playwright
        self._page = None
        self._context = None
        self._browser = None
        self._playwright = None
        if context is not None:
            await _close_quietly(context.close(), "browser context")
        if browser is not None:
            await _close_quietly(browser.close(), "browser")
        if playwright is not None:
            await _close_quietly(playwright.stop(), "Playwright driver")

    async def navigate(self, url: str, *, wait_until: WaitUntil = "load") -> NavigationResult:
        """Load ``url`` in the page.

        HTTP error statuses (4xx/5xx) still produce a document and are returned in the
        result. Network failures and timeouts raise :class:`NavigationError` subclasses.
        """
        page = self.page
        started = time.perf_counter()
        try:
            response = await page.goto(url, wait_until=wait_until)
        except PlaywrightTimeoutError as exc:
            raise NavigationTimeoutError(url, self.settings.navigation_timeout_ms) from exc
        except PlaywrightError as exc:
            code = net_error_code(exc.message)
            raise NavigationFailedError(url, code or _first_line(exc), code) from exc
        return NavigationResult(
            requested_url=url,
            url=page.url,
            status=response.status if response is not None else None,
            status_text=response.status_text if response is not None else "",
            elapsed_ms=round((time.perf_counter() - started) * 1000),
        )

    async def screenshot(self, name: str = "page", *, full_page: bool = False) -> Path:
        """Write a PNG of the page to ``<artifacts_dir>/<session_id>/screenshots/``."""
        page = self.page
        self._screenshot_count += 1
        slug = _UNSAFE_FILENAME_CHARS.sub("-", name).strip("-")[:60] or "page"
        path = self.artifacts_dir / "screenshots" / f"{self._screenshot_count:03d}-{slug}.png"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=path, full_page=full_page)
        except (OSError, PlaywrightError) as exc:
            raise ScreenshotError(f"Could not write screenshot {path}: {exc}") from exc
        return path

    async def _on_dialog(self, dialog: Dialog) -> None:
        accept = dialog.type == "beforeunload"
        event = DialogEvent.model_validate(
            {
                "dialog_type": dialog.type,
                "message": dialog.message,
                "default_value": dialog.default_value,
                "page_url": dialog.page.url if dialog.page is not None else "",
                "response": "accepted" if accept else "dismissed",
            }
        )
        self._events.append(event)
        logger.info(
            "Answered unexpected %s dialog (%s): %s", dialog.type, event.response, event.message
        )
        try:
            if accept:
                await dialog.accept()
            else:
                await dialog.dismiss()
        except PlaywrightError as exc:
            logger.warning("Could not answer %s dialog: %s", dialog.type, _first_line(exc))

    def _on_web_error(self, web_error: WebError) -> None:
        page_url = web_error.page.url if web_error.page is not None else ""
        self._events.append(PageErrorEvent(message=web_error.error.message, page_url=page_url))


def _new_session_id() -> str:
    return f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"


def _first_line(exc: PlaywrightError) -> str:
    return exc.message.strip().splitlines()[0] if exc.message.strip() else type(exc).__name__


async def _close_quietly(closing: Awaitable[None], what: str) -> None:
    try:
        await closing
    except Exception as exc:
        logger.warning("Ignoring error while closing the %s: %s", what, exc)
