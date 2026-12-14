from typing import ClassVar


class BrowserAgentError(Exception):
    """Base class for every error raised by browser_agent."""


class BrowserError(BrowserAgentError):
    """A failure in the browser layer."""


class BrowserLaunchError(BrowserError):
    """Chromium, its context or its page could not be started."""


class SessionNotStartedError(BrowserError):
    """The session was used before ``start()`` or after ``close()``."""


class NavigationError(BrowserError):
    """A navigation did not produce a loaded document."""

    def __init__(self, url: str, reason: str) -> None:
        super().__init__(f"Navigation to {url} failed: {reason}")
        self.url = url
        self.reason = reason


class NavigationTimeoutError(NavigationError):
    """The page did not reach the requested load state within the navigation timeout."""

    def __init__(self, url: str, timeout_ms: int) -> None:
        super().__init__(url, f"timed out after {timeout_ms} ms")
        self.timeout_ms = timeout_ms


class NavigationFailedError(NavigationError):
    """The browser could not load the URL (DNS, refused connection, invalid URL, aborted...)."""

    def __init__(self, url: str, reason: str, error_code: str | None) -> None:
        super().__init__(url, reason)
        self.error_code = error_code


class ScreenshotError(BrowserError):
    """A screenshot could not be captured or written."""


class ObservationError(BrowserAgentError):
    """The page could not be observed, typically because it navigated mid-observation."""


class ActionError(BrowserAgentError):
    """An action could not be carried out."""

    def __init__(self, message: str, *, action_kind: str, agent_id: str | None = None) -> None:
        super().__init__(message)
        self.action_kind = action_kind
        self.agent_id = agent_id


class ActionFailedError(ActionError):
    """The page, as it is now, does not allow the action.

    The executor reports these as a failed ``ActionResult`` (data) rather than raising, because
    the agent loop is expected to react to them: observe again, pick another element, or hand
    over to a human. ``ActionResult.raise_for_error()`` turns the result back into this error.
    """

    failure_kind: ClassVar[str] = "action_failed"


class ElementNotFoundError(ActionFailedError):
    """No element in the page carries the targeted ``data-agent-id`` any more."""

    failure_kind: ClassVar[str] = "element_not_found"


class StaleObservationError(ElementNotFoundError):
    """The page shows a different document than the observation the id came from."""

    failure_kind: ClassVar[str] = "stale_observation"


class ElementNotVisibleError(ActionFailedError):
    """The element exists but is hidden, collapsed or fully transparent."""

    failure_kind: ClassVar[str] = "element_not_visible"


class ElementDisabledError(ActionFailedError):
    """The element is disabled (``disabled`` or ``aria-disabled``)."""

    failure_kind: ClassVar[str] = "element_disabled"


class ElementNotEditableError(ActionFailedError):
    """The element accepts text in principle but is read-only."""

    failure_kind: ClassVar[str] = "element_not_editable"


class UnsupportedElementError(ActionFailedError):
    """The action does not apply to this kind of element (e.g. select on a button)."""

    failure_kind: ClassVar[str] = "unsupported_element"


class OptionNotFoundError(ActionFailedError):
    """The select element has no enabled option with the requested value or label."""

    failure_kind: ClassVar[str] = "option_not_found"


class InvalidActionError(ActionFailedError):
    """The browser rejected the action's input (unknown key, text a number field refuses)."""

    failure_kind: ClassVar[str] = "invalid_action"


class WaitTimedOutError(ActionFailedError):
    """The text a ``wait`` action was waiting for did not appear within its time limit."""

    failure_kind: ClassVar[str] = "wait_timed_out"


class HumanInterventionRequiredError(ActionFailedError):
    """The action touches something only a human should handle. The agent must not proceed."""

    failure_kind: ClassVar[str] = "human_intervention_required"


class SensitiveInputBlockedError(HumanInterventionRequiredError):
    """Typing into a password, one-time-code or card field is not allowed for this executor."""

    failure_kind: ClassVar[str] = "sensitive_input_blocked"


class CaptchaBlockedError(HumanInterventionRequiredError):
    """The target is, or submits, a CAPTCHA. The agent never interacts with CAPTCHAs."""

    failure_kind: ClassVar[str] = "captcha_blocked"


class ActionTimeoutError(ActionError):
    """Playwright did not complete the action, or the navigation it started, in time."""

    def __init__(self, *, action_kind: str, agent_id: str | None, timeout_ms: int) -> None:
        target = f" on {agent_id}" if agent_id else ""
        super().__init__(
            f"{action_kind}{target} timed out after {timeout_ms} ms",
            action_kind=action_kind,
            agent_id=agent_id,
        )
        self.timeout_ms = timeout_ms


class ActionNavigationError(ActionError):
    """The action started a navigation that produced no document (refused, DNS, invalid URL)."""

    def __init__(
        self,
        url: str,
        reason: str,
        error_code: str | None,
        *,
        action_kind: str,
        agent_id: str | None = None,
    ) -> None:
        super().__init__(
            f"Navigation to {url} caused by {action_kind} failed: {reason}",
            action_kind=action_kind,
            agent_id=agent_id,
        )
        self.url = url
        self.reason = reason
        self.error_code = error_code


class ActionExecutionError(ActionError):
    """Playwright failed in a way the executor does not map to a more specific error."""


class DecisionProviderError(BrowserAgentError):
    """A decision model provider (a model server) could not produce an answer.

    The agent loop ends the run with ``model_error`` on these. An answer that arrives but is not
    a valid decision is :class:`~browser_agent.decision.models.InvalidDecisionError` instead,
    which the loop records as a failed step and shows to the model.
    """


class ProviderConfigError(DecisionProviderError):
    """The provider is not configured well enough to send a request (no model name...)."""


class ProviderUnavailableError(DecisionProviderError):
    """The server could not be reached (refused connection, DNS, timeout), after any retries."""

    def __init__(self, url: str, reason: str, *, attempts: int) -> None:
        tries = f" after {attempts} attempts" if attempts > 1 else ""
        super().__init__(f"could not reach {url}{tries}: {reason}")
        self.url = url
        self.reason = reason
        self.attempts = attempts


class ProviderHTTPError(DecisionProviderError):
    """The server answered with an HTTP error status.

    429 and 5xx are retried first (``retryable``); other statuses are raised at once.
    """

    def __init__(self, url: str, status_code: int, detail: str, *, attempts: int) -> None:
        tries = f" after {attempts} attempts" if attempts > 1 else ""
        super().__init__(f"{url} answered HTTP {status_code}{tries}: {detail}")
        self.url = url
        self.status_code = status_code
        self.detail = detail
        self.attempts = attempts

    @property
    def retryable(self) -> bool:
        return self.status_code == 429 or self.status_code >= 500


class ProviderResponseError(DecisionProviderError):
    """The server answered 2xx, but not with a chat-completions response."""
