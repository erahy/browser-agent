"""What a decision model sees (the context) and what it may answer (a decision).

A decision model chooses one next step for the agent: perform one browser action, finish with an
answer, or stop and ask a human. Its raw output (for an LLM, a JSON object) is validated with
:func:`parse_decision`; anything that does not validate becomes :class:`InvalidDecisionError`, so a
malformed answer is never executed.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError

from browser_agent.actions.models import Action, ActionResult, FillAction
from browser_agent.decision.plan import Plan, PlanSteps
from browser_agent.errors import BrowserAgentError
from browser_agent.evaluation.goal import GoalVerdict
from browser_agent.observation.models import PageObservation

Reason = Annotated[str, Field(min_length=1, max_length=1_000)]

MASK = "********"
"""Replaces the text of a fill that must not be kept (see :func:`mask_step`)."""


class _Decision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ActDecision(_Decision):
    """Perform one browser action, chosen from the latest observation."""

    kind: Literal["act"] = "act"
    action: Action
    reason: Reason = Field(description="Why this action moves the task toward the goal.")
    plan: PlanSteps | None = Field(
        default=None,
        description="Short steps toward the goal, in order. Send with the first action, and again "
        "only to replace a plan that no longer fits.",
    )
    plan_step: int | None = Field(
        default=None, description="Number (from 1) of the plan step this action works on."
    )


class FinishDecision(_Decision):
    """The model believes the goal is achieved; ``answer`` is its result for the user.

    This is a claim. Checking it against the goal is a separate step.
    """

    kind: Literal["finish"] = "finish"
    answer: Annotated[str, Field(min_length=1, max_length=10_000)]
    data: dict[str, JsonValue] = Field(
        default_factory=dict, description="Structured result, e.g. the items that were found."
    )


class AskHumanDecision(_Decision):
    """Stop and hand over to a human (login, CAPTCHA, missing information, unsafe step)."""

    kind: Literal["ask_human"] = "ask_human"
    reason: Reason


Decision = Annotated[
    ActDecision | FinishDecision | AskHumanDecision,
    Field(discriminator="kind"),
]

DECISION_ADAPTER: TypeAdapter[Decision] = TypeAdapter(Decision)


class InvalidDecisionError(BrowserAgentError):
    """The model answered, but its answer is not a valid :data:`Decision`."""

    def __init__(self, raw: object, errors: tuple[str, ...]) -> None:
        super().__init__(f"invalid decision: {'; '.join(errors)}")
        self.raw = raw
        self.errors = errors


def parse_decision(data: object) -> Decision:
    """Validate a decoded model answer (a dict) into a typed :data:`Decision`.

    Raises:
        InvalidDecisionError: the answer does not match the decision schema.
    """
    try:
        return DECISION_ADAPTER.validate_python(data)
    except ValidationError as error:
        errors = tuple(
            f"{'.'.join(str(part) for part in detail['loc']) or '<root>'}: {detail['msg']}"
            for detail in error.errors(include_url=False)
        )
        raise InvalidDecisionError(data, errors) from error


def decision_json_schema() -> dict[str, JsonValue]:
    """JSON schema of a decision, for providers with a structured-output mode."""
    schema: dict[str, JsonValue] = DECISION_ADAPTER.json_schema()
    return schema


class StepRecord(BaseModel):
    """One step of a run: the decision taken and what happened when it was carried out."""

    model_config = ConfigDict(frozen=True)

    index: int = Field(ge=1)
    decision: Decision | None = Field(
        default=None, description="None when the model's answer was invalid."
    )
    result: ActionResult | None = Field(
        default=None, description="Set for act decisions that reached the browser."
    )
    changes: tuple[str, ...] = Field(
        default=(), description="What the action changed on the page, one sentence each."
    )
    error: str | None = Field(
        default=None,
        description="Invalid answer, refused action, browser error or rejected finish claim; "
        "None if the step worked.",
    )
    url: str = Field(description="Page URL after the step.")
    repeat_of: int | None = Field(
        default=None,
        description="Index of the first step that did the same action on the same page state; "
        "None when the step did something new.",
    )
    goal_check: GoalVerdict | None = Field(
        default=None,
        description="Goal check of a finish claim, with every criterion's expected and observed "
        "value; set on finish steps of runs given a GoalCheck.",
    )

    @property
    def failed(self) -> bool:
        return self.error is not None

    @property
    def rejected_finish(self) -> bool:
        """A finish claim that failed the goal check and was sent back to the model."""
        return isinstance(self.decision, FinishDecision) and self.failed


def mask_step(step: StepRecord, observed: PageObservation) -> StepRecord:
    """``step`` with the text of a fill into a masked or refused-as-sensitive field masked.

    ``observed`` is the page the decision was made on. The agent loop applies it before it keeps a
    step, so the text is in neither :class:`AgentRun`, the trace, the logs nor the history shown to
    the model. Applying it twice changes nothing.
    """
    decision = step.decision
    if not isinstance(decision, ActDecision) or not isinstance(decision.action, FillAction):
        return step
    if decision.action.text == MASK:
        return step
    target = observed.element(decision.action.agent_id)
    refused = (
        step.result is not None
        and step.result.error is not None
        and step.result.error.kind == "sensitive_input_blocked"
    )
    if not refused and (target is None or not target.value_masked):
        return step
    action = decision.action.model_copy(update={"text": MASK})
    update: dict[str, object] = {"decision": decision.model_copy(update={"action": action})}
    if step.result is not None:
        update["result"] = step.result.model_copy(update={"action": action})
    return step.model_copy(update=update)


class HumanHandoff(BaseModel):
    """One time the run waited for a person, and what the page showed afterwards."""

    model_config = ConfigDict(frozen=True)

    after_step: int = Field(ge=0, description="Steps recorded before it; 0 is the start page.")
    reason: str = Field(description="Why the page needed a person.")
    url: str = Field(description="The page that needed a person.")
    outcome: Literal["resumed", "still_blocked", "stopped"] = Field(
        description="resumed: the page no longer needs a person and the run went on; "
        "still_blocked: the person said it was done but the page still needs one; "
        "stopped: the person ended the run."
    )
    resumed_url: str | None = Field(
        default=None, description="The page observed after the person was done, if they were."
    )
    waited_ms: int = Field(ge=0, description="How long the run waited for the person.")


class DecisionContext(BaseModel):
    """Everything a decision model gets to choose the next step."""

    model_config = ConfigDict(frozen=True)

    goal: str
    observation: PageObservation
    history: tuple[StepRecord, ...] = ()
    start_notes: tuple[str, ...] = Field(
        default=(),
        description="What happened while the start page opened: an HTTP error, dialogs, page "
        "errors. In the words of a change report; empty when nothing did.",
    )
    handoffs: tuple[HumanHandoff, ...] = Field(
        default=(), description="Times a person dealt with a page during the run so far."
    )
    plan: Plan | None = Field(default=None, description="The plan the model last sent, if any.")
    step: int = Field(ge=1, description="Number of the step being decided.")
    max_steps: int = Field(ge=1)

    @property
    def steps_left(self) -> int:
        """Steps still allowed, including the one being decided."""
        return self.max_steps - self.step + 1

    @property
    def rejected_finish(self) -> StepRecord | None:
        """The latest finish claim in the history that the goal check rejected, if any."""
        for step in reversed(self.history):
            if step.rejected_finish:
                return step
        return None
