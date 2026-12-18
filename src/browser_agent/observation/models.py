from pydantic import BaseModel, ConfigDict, Field

AGENT_ID_ATTRIBUTE = "data-agent-id"
# Property on ``window`` holding a random id for the current document. A navigation or reload
# creates a new document, so a different id means agent ids from older observations are stale.
DOCUMENT_ID_PROPERTY = "__browserAgentDocumentId"


def agent_selector(agent_id: str) -> str:
    """CSS selector that targets the element stamped with ``agent_id``."""
    escaped = agent_id.replace("\\", "\\\\").replace('"', '\\"')
    return f'[{AGENT_ID_ATTRIBUTE}="{escaped}"]'


class InteractiveElement(BaseModel):
    """An element the agent could act on, identified by its stamped ``data-agent-id``."""

    model_config = ConfigDict(frozen=True)

    agent_id: str
    tag: str
    role: str | None
    name: str
    label: str | None
    placeholder: str | None
    input_type: str | None
    href: str | None
    value: str | None = Field(description="Current value; masked for password-like fields.")
    value_masked: bool
    checked: bool | None
    visible: bool
    in_viewport: bool
    enabled: bool

    @property
    def selector(self) -> str:
        return agent_selector(self.agent_id)


class PageSignals(BaseModel):
    """Page-level hints that the agent may need a human. Detection only."""

    model_config = ConfigDict(frozen=True)

    has_password_field: bool
    likely_captcha: bool
    captcha_markers: tuple[str, ...]

    @property
    def likely_login_wall(self) -> bool:
        """The page asks for a sign-in: a password input is visible in the main frame.

        The agent loop stops for a human when this is true (ADR 0011). The rule is deliberately
        one fact that can be checked by eye: a visible ``input[type=password]``. Its errors lean
        towards stopping. Sign-up, change-password and header sign-in boxes also count (false
        positives: the run stops on a page it could have read). Missed are sign-ins with no
        password input yet (username-first steps, "Sign in with ..." buttons, magic links),
        password inputs inside iframes or shadow roots, and HTTP authentication dialogs
        (false negatives: the model decides there, and the executor still refuses to type into
        password-like fields).
        """
        return self.has_password_field


class PageObservation(BaseModel):
    """Snapshot of what the agent can see and act on in the main frame."""

    model_config = ConfigDict(frozen=True)

    document_id: str = Field(description="Random id of the observed document; new per load.")
    url: str
    title: str
    text: str
    text_truncated: bool
    elements: tuple[InteractiveElement, ...]
    interactive_total: int
    interactive_visible: int
    elements_truncated: bool
    signals: PageSignals

    def element(self, agent_id: str) -> InteractiveElement | None:
        return next((el for el in self.elements if el.agent_id == agent_id), None)
