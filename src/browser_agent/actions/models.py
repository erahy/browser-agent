"""Typed actions the agent can take, and the results and verifications they produce."""

from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

from browser_agent.browser.events import DialogEvent, PageErrorEvent
from browser_agent.errors import (
    ActionFailedError,
    CaptchaBlockedError,
    ElementDisabledError,
    ElementNotEditableError,
    ElementNotFoundError,
    ElementNotVisibleError,
    InvalidActionError,
    OptionNotFoundError,
    SensitiveInputBlockedError,
    StaleObservationError,
    UnsupportedElementError,
    WaitTimedOutError,
)
from browser_agent.observation.models import PageObservation

AgentId = Annotated[
    str,
    Field(
        pattern=r"^e[1-9][0-9]*$",
        description="data-agent-id of the target element, from the latest observation.",
    ),
]

ScrollDirection = Literal["up", "down", "left", "right"]

MAX_WAIT_MS = 60_000
"""Upper bound of ``wait.timeout_ms`` and of the ``max_wait_ms`` setting that caps it per run."""


class _Action(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    @property
    def target_id(self) -> str | None:
        """The ``data-agent-id`` the action targets, or ``None`` for page-level actions."""
        value = getattr(self, "agent_id", None)
        return value if isinstance(value, str) else None


class ClickAction(_Action):
    """Click an element (link, button, summary, any clickable control)."""

    kind: Literal["click"] = "click"
    agent_id: AgentId


class FillAction(_Action):
    """Replace the content of a text field, text area or contenteditable element."""

    kind: Literal["fill"] = "fill"
    agent_id: AgentId
    text: str = Field(max_length=5_000)


class SelectAction(_Action):
    """Choose one option of a ``<select>``, by option value or by visible label (not both)."""

    kind: Literal["select"] = "select"
    agent_id: AgentId
    value: str | None = None
    label: str | None = None

    @model_validator(mode="after")
    def _value_or_label(self) -> Self:
        if (self.value is None) == (self.label is None):
            raise ValueError("give exactly one of value or label")
        return self


class CheckAction(_Action):
    """Tick a checkbox, radio button or ``role=checkbox``/``switch`` element."""

    kind: Literal["check"] = "check"
    agent_id: AgentId


class UncheckAction(_Action):
    """Untick a checkbox or ``role=checkbox``/``switch`` element (not a radio button)."""

    kind: Literal["uncheck"] = "uncheck"
    agent_id: AgentId


class ScrollAction(_Action):
    """Scroll the page, or a scrollable element when ``agent_id`` is given, by ``amount`` px."""

    kind: Literal["scroll"] = "scroll"
    agent_id: AgentId | None = None
    direction: ScrollDirection = "down"
    amount: int = Field(default=600, gt=0, le=20_000)


class SubmitAction(_Action):
    """Submit the form that contains the element, as if the user pressed its submit button."""

    kind: Literal["submit"] = "submit"
    agent_id: AgentId


class PressAction(_Action):
    """Press a key or chord (``Enter``, ``Escape``, ``Control+A``) on an element or the page."""

    kind: Literal["press"] = "press"
    agent_id: AgentId | None = None
    key: str = Field(min_length=1, max_length=40)


class NavigateAction(_Action):
    """Load an absolute http(s) URL."""

    kind: Literal["navigate"] = "navigate"
    url: str = Field(max_length=2_048)

    @field_validator("url")
    @classmethod
    def _http_url(cls, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError("url must be an absolute http or https URL")
        return url


class GoBackAction(_Action):
    """Go back one entry in the history. At the start of the history of a tab that an action opened,
    close the tab and return to the page it was opened from."""

    kind: Literal["go_back"] = "go_back"


class WaitAction(_Action):
    """Wait for content that appears after a delay, for at most ``timeout_ms``.

    With ``text``, the wait ends as soon as the visible page text contains it (case and
    whitespace are ignored) and fails if it has not appeared in time. Without ``text`` it simply
    waits the whole time. The executor cuts ``timeout_ms`` to its ``max_wait_ms`` setting and
    never waits on a page that shows a CAPTCHA.
    """

    kind: Literal["wait"] = "wait"
    timeout_ms: int = Field(
        default=2_000, gt=0, le=MAX_WAIT_MS, description="Longest time to wait, in milliseconds."
    )
    text: str | None = Field(
        default=None,
        max_length=200,
        description="Visible text to wait for, e.g. a status line that ends the loading state.",
    )

    @field_validator("text")
    @classmethod
    def _collapsed_text(cls, text: str | None) -> str | None:
        if text is None:
            return None
        collapsed = " ".join(text.split())
        if not collapsed:
            raise ValueError("text must not be empty; leave it out to wait without a condition")
        return collapsed


Action = Annotated[
    ClickAction
    | FillAction
    | SelectAction
    | CheckAction
    | UncheckAction
    | ScrollAction
    | SubmitAction
    | PressAction
    | NavigateAction
    | GoBackAction
    | WaitAction,
    Field(discriminator="kind"),
]

ACTION_ADAPTER: TypeAdapter[Action] = TypeAdapter(Action)


def parse_action(data: object) -> Action:
    """Validate a dict (e.g. a model's tool call) into a typed action."""
    return ACTION_ADAPTER.validate_python(data)


FailureKind = Literal[
    "stale_observation",
    "element_not_found",
    "element_not_visible",
    "element_disabled",
    "element_not_editable",
    "unsupported_element",
    "option_not_found",
    "invalid_action",
    "wait_timed_out",
    "sensitive_input_blocked",
    "captcha_blocked",
]

FAILURE_ERRORS: dict[FailureKind, type[ActionFailedError]] = {
    "stale_observation": StaleObservationError,
    "element_not_found": ElementNotFoundError,
    "element_not_visible": ElementNotVisibleError,
    "element_disabled": ElementDisabledError,
    "element_not_editable": ElementNotEditableError,
    "unsupported_element": UnsupportedElementError,
    "option_not_found": OptionNotFoundError,
    "invalid_action": InvalidActionError,
    "wait_timed_out": WaitTimedOutError,
    "sensitive_input_blocked": SensitiveInputBlockedError,
    "captcha_blocked": CaptchaBlockedError,
}

HUMAN_INTERVENTION_KINDS: frozenset[FailureKind] = frozenset(
    {"sensitive_input_blocked", "captcha_blocked"}
)

_FAILURE_KINDS_BY_ERROR: dict[type[ActionFailedError], FailureKind] = {
    error: kind for kind, error in FAILURE_ERRORS.items()
}


class ActionFailure(BaseModel):
    """Why an action was not carried out, when the reason is something the agent can act on."""

    model_config = ConfigDict(frozen=True)

    kind: FailureKind
    message: str
    agent_id: str | None = None

    @property
    def human_intervention_required(self) -> bool:
        return self.kind in HUMAN_INTERVENTION_KINDS

    @classmethod
    def from_error(cls, error: ActionFailedError) -> "ActionFailure":
        kind = _FAILURE_KINDS_BY_ERROR.get(type(error))
        if kind is None:
            raise TypeError(f"No failure kind is registered for {type(error).__name__}")
        return cls(kind=kind, message=str(error), agent_id=error.agent_id)

    def to_error(self, action_kind: str) -> ActionFailedError:
        return FAILURE_ERRORS[self.kind](
            self.message, action_kind=action_kind, agent_id=self.agent_id
        )


class ScrollPosition(BaseModel):
    model_config = ConfigDict(frozen=True)

    x: int
    y: int


class ScrollChange(BaseModel):
    """Scroll offsets of the page (or the scrolled element) before and after a scroll action."""

    model_config = ConfigDict(frozen=True)

    before: ScrollPosition
    after: ScrollPosition

    @property
    def moved(self) -> bool:
        return self.before != self.after


class SelectedOption(BaseModel):
    """The ``<option>`` a select action resolved to (label is the option's visible text)."""

    model_config = ConfigDict(frozen=True)

    value: str
    label: str


class WaitOutcome(BaseModel):
    """How a wait action ended."""

    model_config = ConfigDict(frozen=True)

    timeout_ms: int = Field(gt=0, description="The limit that applied, after the settings cap.")
    capped: bool = Field(description="The action asked for longer than ``max_wait_ms`` allows.")
    waited_ms: int = Field(ge=0)
    condition_met: bool | None = Field(
        description="Whether the awaited text was shown in time; None for a wait without text."
    )


class ActionResult(BaseModel):
    """What happened when an action ran: success or a typed failure, plus side effects."""

    model_config = ConfigDict(frozen=True)

    action: Action
    success: bool
    error: ActionFailure | None = None
    url_before: str
    url_after: str
    navigated: bool = Field(description="The main frame navigated, same-document included.")
    http_status: int | None = Field(
        default=None, description="Status of the document the action loaded, if it loaded one."
    )
    tab: Literal["opened", "closed"] | None = Field(
        default=None,
        description="opened: the action opened a tab, which is now the current page. closed: the "
        "current tab was closed and the page it was opened from is current again.",
    )
    dialogs: tuple[DialogEvent, ...] = ()
    page_errors: tuple[PageErrorEvent, ...] = ()
    selected_option: SelectedOption | None = None
    scroll: ScrollChange | None = None
    wait: WaitOutcome | None = None
    duration_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def _error_iff_failed(self) -> Self:
        if self.success == (self.error is not None):
            raise ValueError("a failed result needs an error and a successful one must not")
        return self

    @property
    def human_intervention_required(self) -> bool:
        return self.error is not None and self.error.human_intervention_required

    def raise_for_error(self) -> None:
        """Raise the typed :class:`ActionFailedError` for a failed result; no-op on success."""
        if self.error is not None:
            raise self.error.to_error(self.action.kind)


class TargetVerification(BaseModel):
    """The targeted element before and after the action, within the same document.

    ``present_*`` means listed in the observation, which by default lists visible elements
    only, so ``present_after=False`` covers both "removed" and "hidden".
    """

    model_config = ConfigDict(frozen=True)

    agent_id: str
    present_before: bool
    present_after: bool
    value_before: str | None
    value_after: str | None
    value_masked: bool
    checked_before: bool | None
    checked_after: bool | None
    expected_value: str | None = None
    value_matches: bool | None = Field(
        default=None, description="None when nothing was expected or the value is masked/unknown."
    )
    expected_checked: bool | None = None
    checked_matches: bool | None = None

    @property
    def disappeared(self) -> bool:
        return self.present_before and not self.present_after


class ActionVerification(BaseModel):
    """Factual differences between the observations before and after an action.

    It reports what changed; whether that achieves the goal is decided elsewhere. Element-level
    differences are only computed within one document, because agent ids restart on navigation.
    """

    model_config = ConfigDict(frozen=True)

    action_succeeded: bool
    new_document: bool
    url_changed: bool
    title_changed: bool
    text_changed: bool
    elements_added: tuple[str, ...] = ()
    elements_removed: tuple[str, ...] = ()
    values_changed: tuple[str, ...] = ()
    checked_changed: tuple[str, ...] = ()
    enabled_changed: tuple[str, ...] = ()
    target: TargetVerification | None = None
    scrolled: bool | None = None
    wait_condition_met: bool | None = Field(
        default=None, description="None unless the action was a wait for a text."
    )
    new_dialogs: int = 0
    new_page_errors: int = 0
    changes: tuple[str, ...] = Field(default=(), description="One plain sentence per change.")

    @property
    def page_changed(self) -> bool:
        return bool(self.changes)


class ActionOutcome(BaseModel):
    """An executed action, the observation taken after it, and the verification of the two."""

    model_config = ConfigDict(frozen=True)

    result: ActionResult
    verification: ActionVerification
    observation: PageObservation
