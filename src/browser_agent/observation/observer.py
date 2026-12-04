from functools import cache
from importlib.resources import files

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page
from pydantic import ValidationError

from browser_agent.errors import ObservationError
from browser_agent.observation.models import (
    AGENT_ID_ATTRIBUTE,
    DOCUMENT_ID_PROPERTY,
    PageObservation,
)

DEFAULT_MAX_ELEMENTS = 150
DEFAULT_MAX_TEXT_CHARS = 4_000


@cache
def _observe_script() -> str:
    return files("browser_agent.observation").joinpath("observe.js").read_text(encoding="utf-8")


async def observe_page(
    page: Page,
    *,
    max_elements: int = DEFAULT_MAX_ELEMENTS,
    max_text_chars: int = DEFAULT_MAX_TEXT_CHARS,
    include_hidden: bool = False,
) -> PageObservation:
    """Observe the page's main frame and stamp ``data-agent-id`` on its interactive elements.

    Elements are listed in document order. Every interactive element is stamped, even
    hidden ones or those beyond ``max_elements``, so ids stay stable as the page changes.
    """
    if max_elements < 1:
        raise ValueError("max_elements must be at least 1")
    if max_text_chars < 0:
        raise ValueError("max_text_chars must not be negative")
    options = {
        "attribute": AGENT_ID_ATTRIBUTE,
        "documentIdProperty": DOCUMENT_ID_PROPERTY,
        "maxElements": max_elements,
        "maxTextChars": max_text_chars,
        "includeHidden": include_hidden,
    }
    try:
        raw = await page.evaluate(_observe_script(), options)
    except PlaywrightError as exc:
        raise ObservationError(f"Could not observe {page.url}: {exc.message}") from exc
    try:
        return PageObservation.model_validate(raw)
    except ValidationError as exc:
        raise ObservationError(
            f"Observation of {page.url} returned unexpected data: {exc}"
        ) from exc
