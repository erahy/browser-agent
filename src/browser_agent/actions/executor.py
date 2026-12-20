"""Run typed actions against the live page and report what happened.

Failure policy (see docs/adr/0002-action-layer.md):

- Failures caused by the page's current state are **data**: the executor returns an
  ``ActionResult`` with ``success=False`` and an ``ActionFailure`` whose ``kind`` says why
  (stale observation, element gone, hidden, disabled, read-only, wrong element type, missing
  option, input the browser rejected, a wait whose text did not appear in time, and the two
  human hand-offs: sensitive input and CAPTCHA).
  The agent loop reacts to these by observing again, choosing another action or asking a human.
- Failures of the browser machinery are **exceptions**, as for navigation in ADR 0001:
  ``ActionTimeoutError`` (Playwright or the navigation the action started did not finish in
  time), ``ActionNavigationError`` (the action started a navigation that produced no document)
  and ``ActionExecutionError`` (an unexpected Playwright error).
"""

import asyncio
import contextlib
import time
from collections.abc import Coroutine
from functools import cache
from importlib.resources import files
from typing import Any, Literal, TypeVar

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Locator, Page, Request, Response
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from pydantic import BaseModel, ConfigDict

from browser_agent.actions.models import (
    Action,
    ActionFailure,
    ActionOutcome,
    ActionResult,
    CheckAction,
    ClickAction,
    FillAction,
    GoBackAction,
    NavigateAction,
    PressAction,
    ScrollAction,
    ScrollChange,
    SelectAction,
    SelectedOption,
    SubmitAction,
    UncheckAction,
    WaitAction,
    WaitOutcome,
)
from browser_agent.actions.verify import verify_action
from browser_agent.browser.events import DialogEvent, PageErrorEvent
from browser_agent.browser.navigation import net_error_code
from browser_agent.browser.session import BrowserSession
from browser_agent.errors import (
    ActionExecutionError,
    ActionFailedError,
    ActionNavigationError,
    ActionTimeoutError,
    CaptchaBlockedError,
    ElementDisabledError,
    ElementNotEditableError,
    ElementNotFoundError,
    ElementNotVisibleError,
    InvalidActionError,
    ObservationError,
    OptionNotFoundError,
    SensitiveInputBlockedError,
    StaleObservationError,
    UnsupportedElementError,
    WaitTimedOutError,
)
from browser_agent.observation.models import (
    DOCUMENT_ID_PROPERTY,
    PageObservation,
    agent_selector,
)
from browser_agent.observation.observer import observe_page

T = TypeVar("T")

# Elements that are, or belong to, a CAPTCHA widget. Mirrors the markers observe.js reports.
CAPTCHA_SELECTOR = ", ".join(
    [
        ".g-recaptcha",
        ".h-captcha",
        ".cf-turnstile",
        "[data-sitekey]",
        "[id*=captcha i]",
        "[class*=captcha i]",
        "[name*=captcha i]",
    ]
)

_DOCUMENT_ID_SCRIPT = f"() => window.{DOCUMENT_ID_PROPERTY} ?? null"

# Lets click handlers run and lets a navigation the action scheduled start before we look.
_SETTLE_SCRIPT = (
    "() => new Promise((resolve) => requestAnimationFrame(() => setTimeout(resolve, 0)))"
)

_SCROLL_PAGE_SCRIPT = """(delta) => {
  const position = () => ({ x: Math.round(window.scrollX), y: Math.round(window.scrollY) });
  const before = position();
  window.scrollBy({ left: delta.dx, top: delta.dy, behavior: "instant" });
  return { before, after: position() };
}"""

_SCROLL_ELEMENT_SCRIPT = """(el, delta) => {
  const position = () => ({ x: Math.round(el.scrollLeft), y: Math.round(el.scrollTop) });
  const before = position();
  el.scrollBy({ left: delta.dx, top: delta.dy, behavior: "instant" });
  return { before, after: position() };
}"""

_SUBMIT_SCRIPT = """(el) => {
  const form = el.form || el.closest("form");
  const tag = el.tagName.toLowerCase();
  const type = (el.getAttribute("type") || "").toLowerCase();
  const submitter =
    (tag === "button" && (type === "" || type === "submit")) ||
    (tag === "input" && (type === "submit" || type === "image"));
  if (submitter && el.form === form) {
    form.requestSubmit(el);
  } else {
    form.requestSubmit();
  }
}"""

# What a wait looks at: the visible text, collapsed and lowercased like the awaited text, and
# whether a CAPTCHA element is in the page.
_WAIT_PROBE_SCRIPT = """({ text, captchaSelector }) => {
  const body = document.body ? document.body.innerText : "";
  return {
    shown: text !== null && body.replace(/\\s+/g, " ").toLowerCase().includes(text),
    captcha: document.querySelector(captchaSelector) !== null,
  };
}"""

_WAIT_POLL_S = 0.1

# A tab that appears during one of these was opened by the page on its own.
_NEVER_OPENS_TAB = (NavigateAction, GoBackAction, ScrollAction, WaitAction)

_CONTEXT_DESTROYED = "Execution context was destroyed"


@cache
def _target_script() -> str:
    return files("browser_agent.actions").joinpath("target.js").read_text(encoding="utf-8")


class _Option(BaseModel):
    model_config = ConfigDict(frozen=True)

    value: str
    label: str
    disabled: bool


class _TargetState(BaseModel):
    """Live state of the target element, read by target.js just before acting."""

    model_config = ConfigDict(frozen=True)

    tag: str
    input_type: str | None
    role: str | None
    visible: bool
    enabled: bool
    text_entry: bool
    read_only: bool
    checkable: bool
    is_radio: bool
    is_select: bool
    options: tuple[_Option, ...]
    in_form: bool
    sensitive: bool
    captcha: bool


class _Effects(BaseModel):
    selected_option: SelectedOption | None = None
    scroll: ScrollChange | None = None
    wait: WaitOutcome | None = None


class _WaitProbe(BaseModel):
    shown: bool
    captcha: bool


class _NavigationTracker:
    """Watches main-frame navigations while one action runs."""

    def __init__(self, page: Page) -> None:
        self._page = page
        self.navigated = False
        self.pending = False
        self.http_status: int | None = None
        self.failure: tuple[str, str] | None = None
        self.settled = asyncio.Event()
        self.settled.set()

    def attach(self) -> None:
        self._page.on("request", self._on_request)
        self._page.on("response", self._on_response)
        self._page.on("requestfailed", self._on_request_failed)
        self._page.on("framenavigated", self._on_frame_navigated)

    def detach(self) -> None:
        self._page.remove_listener("request", self._on_request)
        self._page.remove_listener("response", self._on_response)
        self._page.remove_listener("requestfailed", self._on_request_failed)
        self._page.remove_listener("framenavigated", self._on_frame_navigated)

    def _is_main_navigation(self, request: Request) -> bool:
        try:
            return request.is_navigation_request() and request.frame == self._page.main_frame
        except PlaywrightError:
            return False

    def _on_request(self, request: Request) -> None:
        if self._is_main_navigation(request):
            self.pending = True
            self.settled.clear()

    def _on_response(self, response: Response) -> None:
        if self._is_main_navigation(response.request):
            self.http_status = response.status
            self.failure = None

    def _on_request_failed(self, request: Request) -> None:
        if self._is_main_navigation(request):
            self.failure = (request.url, request.failure or "navigation failed")
            self.pending = False
            self.settled.set()

    def _on_frame_navigated(self, frame: Frame) -> None:
        if frame == self._page.main_frame:
            self.navigated = True
            self.pending = False
            self.settled.set()


class _NewTabTracker:
    """Watches for a tab that one action opens.

    Playwright reports a tab only once its first response arrives, which on a slow server is long
    after the click has returned. Its navigation request is reported at once, though without a
    frame, because the tab does not exist yet. That is how a tab is known to be on its way.
    """

    def __init__(self, page: Page) -> None:
        self._context = page.context
        self._request: Request | None = None
        self.tab: Page | None = None
        self.http_status: int | None = None
        self.failure: tuple[str, str] | None = None
        self.settled = asyncio.Event()
        self.settled.set()

    def attach(self) -> None:
        self._context.on("request", self._on_request)
        self._context.on("response", self._on_response)
        self._context.on("requestfailed", self._on_request_failed)
        self._context.on("page", self._on_page)

    def detach(self) -> None:
        self._context.remove_listener("request", self._on_request)
        self._context.remove_listener("response", self._on_response)
        self._context.remove_listener("requestfailed", self._on_request_failed)
        self._context.remove_listener("page", self._on_page)

    def _on_request(self, request: Request) -> None:
        if not request.is_navigation_request():
            return
        try:
            _ = request.frame
        except PlaywrightError:
            self._request = request
            self.failure = None
            self.settled.clear()

    def _on_response(self, response: Response) -> None:
        if response.request is self._request:
            self.http_status = response.status

    def _on_request_failed(self, request: Request) -> None:
        if request is self._request:
            self.failure = (request.url, request.failure or "navigation failed")
            self.settled.set()

    def _on_page(self, tab: Page) -> None:
        self.tab = tab
        self.settled.set()


class ActionExecutor:
    """Executes actions in a :class:`BrowserSession` page, targeting ``data-agent-id``.

    ``allow_sensitive_input`` must be set explicitly (it is never part of an action) before the
    executor will type into password, one-time-code or card fields. CAPTCHA elements, and forms
    that contain one, are never acted on, and a ``wait`` is refused on a page that shows a
    CAPTCHA, so waiting cannot be used to sit one out. A ``wait`` never takes longer than the
    ``max_wait_ms`` setting.

    When an action on an element or a key press opens a tab, the session moves to it, and going
    back from its first page closes it (ADR 0015). Tabs a page opens at other times are left alone.
    """

    def __init__(self, session: BrowserSession, *, allow_sensitive_input: bool = False) -> None:
        self._session = session
        self._allow_sensitive_input = allow_sensitive_input

    @property
    def _action_timeout_ms(self) -> int:
        return self._session.settings.action_timeout_ms

    @property
    def _navigation_timeout_ms(self) -> int:
        return self._session.settings.navigation_timeout_ms

    async def perform(
        self, action: Action, observation: PageObservation, *, include_hidden: bool = False
    ) -> ActionOutcome:
        """Execute ``action``, observe the page again and verify what changed.

        Pass the same ``include_hidden`` the ``observation`` was taken with, so that elements
        are compared like for like.
        """
        result = await self.execute(action, observation)
        page = self._session.page
        try:
            after = await observe_page(page, include_hidden=include_hidden)
        except ObservationError:
            if self._session.page is page:
                raise
            # The tab closed itself after the action was over.
            result = result.model_copy(
                update={"tab": "closed", "url_after": self._session.page.url}
            )
            after = await observe_page(self._session.page, include_hidden=include_hidden)
        verification = verify_action(action, result, observation, after)
        return ActionOutcome(result=result, verification=verification, observation=after)

    async def execute(self, action: Action, observation: PageObservation) -> ActionResult:
        """Execute ``action``; ``observation`` is the one the action was chosen from."""
        page = self._session.page
        events_before = len(self._session.events)
        url_before = page.url
        tracker = _NavigationTracker(page)
        new_tab = _NewTabTracker(page)
        failure: ActionFailure | None = None
        effects = _Effects()
        started = time.perf_counter()
        tracker.attach()
        new_tab.attach()
        try:
            try:
                try:
                    effects = await self._dispatch(page, action, observation)
                except ActionExecutionError:
                    if self._session.page is page:
                        raise  # otherwise the action closed its own tab, which is an outcome
                await self._settle(page, action, tracker)
                if isinstance(action, GoBackAction) and not tracker.navigated:
                    await self._session.close_tab()
                elif not isinstance(action, _NEVER_OPENS_TAB):
                    await self._follow_new_tab(action, new_tab)
                if isinstance(action, WaitAction) and effects.wait is not None:
                    self._require_wait_met(action, effects.wait)
            except ActionFailedError as exc:
                failure = ActionFailure.from_error(exc)
            failed_navigation = tracker.failure or new_tab.failure
            if failed_navigation is not None:
                url, reason = failed_navigation
                code = net_error_code(reason)
                if code != "ERR_ABORTED":
                    raise ActionNavigationError(
                        url,
                        code or reason,
                        code,
                        action_kind=action.kind,
                        agent_id=action.target_id,
                    )
        finally:
            tracker.detach()
            new_tab.detach()
        duration_ms = round((time.perf_counter() - started) * 1000)
        new_events = self._session.events[events_before:]
        current = self._session.page
        tab: Literal["opened", "closed"] | None = None
        if current is not page:
            tab = "closed" if page.is_closed() else "opened"
        http_status = tracker.http_status if tracker.navigated else None
        return ActionResult(
            action=action,
            success=failure is None,
            error=failure,
            url_before=url_before,
            url_after=current.url,
            navigated=tracker.navigated,
            http_status=new_tab.http_status if tab == "opened" else http_status,
            tab=tab,
            dialogs=tuple(e for e in new_events if isinstance(e, DialogEvent)),
            page_errors=tuple(e for e in new_events if isinstance(e, PageErrorEvent)),
            selected_option=effects.selected_option,
            scroll=effects.scroll,
            wait=effects.wait,
            duration_ms=duration_ms,
        )

    async def _dispatch(self, page: Page, action: Action, observation: PageObservation) -> _Effects:
        match action:
            case NavigateAction():
                await self._navigate(page, action)
                return _Effects()
            case GoBackAction():
                await self._go_back(page, action)
                return _Effects()
            case ScrollAction(agent_id=None):
                return _Effects(scroll=await self._scroll_page(page, action))
            case PressAction(agent_id=None):
                await self._guard(action, page.keyboard.press(action.key))
                return _Effects()
            case WaitAction():
                return _Effects(wait=await self._wait(page, action, observation))
            case _:
                pass

        target, state = await self._resolve(page, action, observation)
        timeout = self._action_timeout_ms
        match action:
            case ClickAction():
                self._require_enabled(action, state)
                await self._guard(action, target.click(timeout=timeout))
            case FillAction():
                self._require_typing_allowed(action, state, observation)
                self._require_enabled(action, state)
                if not state.text_entry:
                    raise self._failure(UnsupportedElementError, action, _describe(state))
                if state.read_only:
                    raise self._failure(ElementNotEditableError, action, "the field is read-only")
                await self._guard(action, target.fill(action.text, timeout=timeout))
            case SelectAction():
                self._require_typing_allowed(action, state, observation)
                self._require_enabled(action, state)
                option = self._pick_option(action, state)
                await self._guard(action, target.select_option(value=option.value, timeout=timeout))
                return _Effects(selected_option=option)
            case CheckAction() | UncheckAction():
                self._require_enabled(action, state)
                if not state.checkable:
                    raise self._failure(UnsupportedElementError, action, _describe(state))
                if isinstance(action, UncheckAction):
                    if state.is_radio:
                        raise self._failure(
                            UnsupportedElementError, action, "a radio button cannot be unchecked"
                        )
                    await self._guard(action, target.uncheck(timeout=timeout))
                else:
                    await self._guard(action, target.check(timeout=timeout))
            case ScrollAction():
                delta = _scroll_delta(action)
                raw = await self._guard(
                    action, target.evaluate(_SCROLL_ELEMENT_SCRIPT, delta, timeout=timeout)
                )
                return _Effects(scroll=ScrollChange.model_validate(raw))
            case SubmitAction():
                self._require_enabled(action, state)
                if not state.in_form:
                    raise self._failure(UnsupportedElementError, action, "it is not in a form")
                try:
                    await self._guard(action, target.evaluate(_SUBMIT_SCRIPT, timeout=timeout))
                except ActionExecutionError as exc:
                    # The submission replaced the document before evaluate returned.
                    if _CONTEXT_DESTROYED not in str(exc):
                        raise
            case PressAction():
                self._require_typing_allowed(action, state, observation)
                self._require_enabled(action, state)
                await self._guard(action, target.press(action.key, timeout=timeout))
        return _Effects()

    async def _resolve(
        self, page: Page, action: Action, observation: PageObservation
    ) -> tuple[Locator, _TargetState]:
        agent_id = action.target_id
        assert agent_id is not None
        try:
            live_document = await page.evaluate(_DOCUMENT_ID_SCRIPT)
        except PlaywrightError:
            live_document = None  # the page is between documents
        if live_document != observation.document_id:
            raise self._failure(
                StaleObservationError,
                action,
                "the page has loaded a new document since the observation; observe again",
            )
        locator = page.locator(agent_selector(agent_id))
        if await self._guard(action, locator.count()) == 0:
            raise self._failure(
                ElementNotFoundError, action, "no element has this id in the page any more"
            )
        target = locator.first
        raw = await self._guard(
            action,
            target.evaluate(
                _target_script(),
                {"captchaSelector": CAPTCHA_SELECTOR},
                timeout=self._action_timeout_ms,
            ),
        )
        state = _TargetState.model_validate(raw)
        if state.captcha:
            raise self._failure(
                CaptchaBlockedError,
                action,
                "the element is, or submits, a CAPTCHA; a human has to complete it",
            )
        if not state.visible:
            raise self._failure(ElementNotVisibleError, action, "the element is not visible")
        return target, state

    def _require_enabled(self, action: Action, state: _TargetState) -> None:
        if not state.enabled:
            raise self._failure(ElementDisabledError, action, "the element is disabled")

    def _require_typing_allowed(
        self, action: Action, state: _TargetState, observation: PageObservation
    ) -> None:
        agent_id = action.target_id
        observed = observation.element(agent_id) if agent_id is not None else None
        sensitive = state.sensitive or (observed is not None and observed.value_masked)
        if sensitive and not self._allow_sensitive_input:
            raise self._failure(
                SensitiveInputBlockedError,
                action,
                "the field holds a password, one-time code or card data; a human has to fill it",
            )

    def _pick_option(self, action: SelectAction, state: _TargetState) -> SelectedOption:
        if not state.is_select:
            raise self._failure(UnsupportedElementError, action, _describe(state))
        if action.value is not None:
            wanted = f"value {action.value!r}"
            matches = [o for o in state.options if o.value == action.value]
        else:
            label = " ".join((action.label or "").split())
            wanted = f"label {label!r}"
            matches = [o for o in state.options if o.label == label]
        enabled = [o for o in matches if not o.disabled]
        if not enabled:
            reason = "is disabled" if matches else "does not exist"
            raise self._failure(OptionNotFoundError, action, f"the option with {wanted} {reason}")
        return SelectedOption(value=enabled[0].value, label=enabled[0].label)

    async def _navigate(self, page: Page, action: NavigateAction) -> None:
        try:
            await page.goto(action.url, timeout=self._navigation_timeout_ms)
        except PlaywrightTimeoutError as exc:
            raise ActionTimeoutError(
                action_kind=action.kind, agent_id=None, timeout_ms=self._navigation_timeout_ms
            ) from exc
        except PlaywrightError as exc:
            code = net_error_code(exc.message)
            raise ActionNavigationError(
                action.url, code or _first_line(exc), code, action_kind=action.kind
            ) from exc

    async def _go_back(self, page: Page, action: GoBackAction) -> None:
        try:
            await page.go_back(timeout=self._navigation_timeout_ms)
        except PlaywrightTimeoutError as exc:
            raise ActionTimeoutError(
                action_kind=action.kind, agent_id=None, timeout_ms=self._navigation_timeout_ms
            ) from exc
        except PlaywrightError as exc:
            code = net_error_code(exc.message)
            raise ActionNavigationError(
                page.url, code or _first_line(exc), code, action_kind=action.kind
            ) from exc

    async def _scroll_page(self, page: Page, action: ScrollAction) -> ScrollChange:
        raw = await self._guard(action, page.evaluate(_SCROLL_PAGE_SCRIPT, _scroll_delta(action)))
        return ScrollChange.model_validate(raw)

    async def _wait(
        self, page: Page, action: WaitAction, observation: PageObservation
    ) -> WaitOutcome:
        """Wait until the page shows the action's text, or for the whole (capped) time."""
        limit = self._session.settings.max_wait_ms
        timeout_ms = min(action.timeout_ms, limit)
        text = None if action.text is None else action.text.lower()
        started = time.perf_counter()
        deadline = started + timeout_ms / 1000
        met = False
        captcha = observation.signals.likely_captcha
        while not captcha:
            probe = await self._probe(page, text, deadline)
            if probe is not None:
                met, captcha = probe.shown, probe.captcha
            remaining = deadline - time.perf_counter()
            if met or captcha or remaining <= 0:
                break
            await asyncio.sleep(remaining if text is None else min(_WAIT_POLL_S, remaining))
        if captcha:
            raise self._failure(
                CaptchaBlockedError,
                action,
                "the page shows a CAPTCHA; a human has to complete it",
            )
        return WaitOutcome(
            timeout_ms=timeout_ms,
            capped=action.timeout_ms > limit,
            waited_ms=round((time.perf_counter() - started) * 1000),
            condition_met=None if text is None else met,
        )

    async def _probe(self, page: Page, text: str | None, deadline: float) -> _WaitProbe | None:
        """Look at the page once; None while it is between documents or too busy to answer."""
        arg = {"text": text, "captchaSelector": CAPTCHA_SELECTOR}
        budget = max(deadline - time.perf_counter(), _WAIT_POLL_S)
        try:
            raw = await asyncio.wait_for(page.evaluate(_WAIT_PROBE_SCRIPT, arg), budget)
        except (PlaywrightError, TimeoutError):
            return None
        return _WaitProbe.model_validate(raw)

    def _require_wait_met(self, action: WaitAction, outcome: WaitOutcome) -> None:
        if outcome.condition_met is False:
            raise self._failure(
                WaitTimedOutError,
                action,
                f"the page did not show {action.text!r} within {outcome.timeout_ms} ms",
            )

    async def _settle(self, page: Page, action: Action, tracker: _NavigationTracker) -> None:
        """Wait for handlers to run and for any navigation the action started to load."""
        # A navigation may replace the document mid-evaluate, or the page may be busy: carry on.
        with contextlib.suppress(PlaywrightError, TimeoutError):
            await asyncio.wait_for(page.evaluate(_SETTLE_SCRIPT), self._action_timeout_ms / 1000)
        timeout_ms = self._navigation_timeout_ms
        if tracker.pending:
            try:
                await asyncio.wait_for(tracker.settled.wait(), timeout_ms / 1000)
            except TimeoutError as exc:
                raise ActionTimeoutError(
                    action_kind=action.kind, agent_id=action.target_id, timeout_ms=timeout_ms
                ) from exc
        if tracker.navigated:
            try:
                await page.wait_for_load_state("load", timeout=timeout_ms)
            except PlaywrightTimeoutError as exc:
                raise ActionTimeoutError(
                    action_kind=action.kind, agent_id=action.target_id, timeout_ms=timeout_ms
                ) from exc
            except PlaywrightError:
                pass  # navigated again meanwhile; the result reports the final URL

    async def _follow_new_tab(self, action: Action, new_tab: _NewTabTracker) -> None:
        """If the action opened a tab, make it the session's page and wait for it to load."""
        timeout_ms = self._navigation_timeout_ms
        timed_out = ActionTimeoutError(
            action_kind=action.kind, agent_id=action.target_id, timeout_ms=timeout_ms
        )
        try:
            await asyncio.wait_for(new_tab.settled.wait(), timeout_ms / 1000)
        except TimeoutError as exc:
            raise timed_out from exc
        tab = new_tab.tab
        if new_tab.failure is not None or tab is None or tab.is_closed():
            return
        self._session.follow_tab(tab)
        try:
            await tab.wait_for_load_state("load", timeout=timeout_ms)
        except PlaywrightTimeoutError as exc:
            raise timed_out from exc
        except PlaywrightError:
            pass  # closed or navigated again meanwhile; the result reports the final page

    async def _guard(self, action: Action, call: Coroutine[Any, Any, T]) -> T:
        """Await a Playwright call and translate its errors into action errors."""
        try:
            return await call
        except PlaywrightTimeoutError as exc:
            raise ActionTimeoutError(
                action_kind=action.kind,
                agent_id=action.target_id,
                timeout_ms=self._action_timeout_ms,
            ) from exc
        except PlaywrightError as exc:
            raise self._map_playwright_error(action, exc) from exc

    def _map_playwright_error(self, action: Action, exc: PlaywrightError) -> Exception:
        message = exc.message
        if "not attached to the DOM" in message or "Element is not attached" in message:
            return self._failure(ElementNotFoundError, action, "the element was removed")
        if "Unknown key" in message:
            return self._failure(InvalidActionError, action, _first_line(exc))
        if "Cannot type text into" in message or "Malformed value" in message:
            return self._failure(InvalidActionError, action, _first_line(exc))
        return ActionExecutionError(
            f"{action.kind} failed: {_first_line(exc)}",
            action_kind=action.kind,
            agent_id=action.target_id,
        )

    @staticmethod
    def _failure(error: type[ActionFailedError], action: Action, reason: str) -> ActionFailedError:
        target = f" {action.target_id}" if action.target_id else ""
        return error(
            f"Cannot {action.kind}{target}: {reason}.",
            action_kind=action.kind,
            agent_id=action.target_id,
        )


def _scroll_delta(action: ScrollAction) -> dict[str, int]:
    match action.direction:
        case "down":
            return {"dx": 0, "dy": action.amount}
        case "up":
            return {"dx": 0, "dy": -action.amount}
        case "right":
            return {"dx": action.amount, "dy": 0}
        case "left":
            return {"dx": -action.amount, "dy": 0}


def _describe(state: _TargetState) -> str:
    kind = f"{state.tag}[type={state.input_type}]" if state.input_type else state.tag
    role = f" (role {state.role})" if state.role else ""
    return f"the action does not apply to a {kind}{role}"


def _first_line(exc: PlaywrightError) -> str:
    return exc.message.strip().splitlines()[0] if exc.message.strip() else type(exc).__name__
