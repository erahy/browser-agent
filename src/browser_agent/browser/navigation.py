import re
from typing import Literal

from pydantic import BaseModel, ConfigDict

WaitUntil = Literal["commit", "domcontentloaded", "load", "networkidle"]

_NET_ERROR = re.compile(r"\bnet::(ERR_[A-Z0-9_]+)")


class NavigationResult(BaseModel):
    """Outcome of a navigation that produced a document, including HTTP error pages."""

    model_config = ConfigDict(frozen=True)

    requested_url: str
    url: str
    status: int | None
    status_text: str
    elapsed_ms: int

    @property
    def is_http_error(self) -> bool:
        return self.status is not None and self.status >= 400


def net_error_code(message: str) -> str | None:
    """Extract a Chromium ``net::ERR_*`` code from a Playwright error message."""
    match = _NET_ERROR.search(message)
    return match.group(1) if match else None
