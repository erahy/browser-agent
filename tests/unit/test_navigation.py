import pytest

from browser_agent.browser.navigation import NavigationResult, net_error_code


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "Page.goto: net::ERR_CONNECTION_REFUSED at http://127.0.0.1:9/\nCall log:",
            "ERR_CONNECTION_REFUSED",
        ),
        ("net::ERR_NAME_NOT_RESOLVED at http://nowhere.invalid/", "ERR_NAME_NOT_RESOLVED"),
        ("Page.goto: Protocol error (Page.navigate): Cannot navigate to invalid URL", None),
    ],
)
def test_net_error_code(message: str, expected: str | None) -> None:
    assert net_error_code(message) == expected


@pytest.mark.parametrize(
    ("status", "is_error"), [(200, False), (304, False), (404, True), (None, False)]
)
def test_is_http_error(status: int | None, is_error: bool) -> None:
    result = NavigationResult(
        requested_url="http://x/", url="http://x/", status=status, status_text="", elapsed_ms=1
    )
    assert result.is_http_error is is_error
