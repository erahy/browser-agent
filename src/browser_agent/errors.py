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
