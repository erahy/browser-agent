from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

DialogType = Literal["alert", "confirm", "prompt", "beforeunload"]


def _now() -> datetime:
    return datetime.now(UTC)


class DialogEvent(BaseModel):
    """A JavaScript dialog the page opened and the session answered on its own."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["dialog"] = "dialog"
    dialog_type: DialogType
    message: str
    default_value: str
    page_url: str
    response: Literal["dismissed", "accepted"]
    at: datetime = Field(default_factory=_now)


class PageErrorEvent(BaseModel):
    """An uncaught JavaScript exception thrown by the page."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["page_error"] = "page_error"
    message: str
    page_url: str
    at: datetime = Field(default_factory=_now)


BrowserEvent = Annotated[DialogEvent | PageErrorEvent, Field(discriminator="kind")]
