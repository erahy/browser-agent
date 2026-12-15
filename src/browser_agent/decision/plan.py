"""The model's own plan for a run: a few short steps and the one it says it is working on.

The plan is written by the model and shown back to it on later turns. It is a note, not a
program: the loop never executes it, and nothing in it can stop or trigger an action. Progress
is what the model reports, so "on step 3" does not mean that steps 1 and 2 worked.
"""

import logging
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

logger = logging.getLogger(__name__)

MAX_PLAN_STEPS = 10

PlanStep = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
PlanSteps = Annotated[tuple[PlanStep, ...], Field(max_length=MAX_PLAN_STEPS)]


class Plan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    steps: PlanSteps = Field(min_length=1)
    current: int = Field(default=1, ge=1, description="1-based step the model says it is on.")
    revision: int = Field(default=1, ge=1, description="1 for the first plan of the run.")
    set_at_step: int = Field(ge=1, description="Run step whose decision set this version.")

    @model_validator(mode="after")
    def _current_is_a_step(self) -> Self:
        if self.current > len(self.steps):
            raise ValueError(f"current is {self.current}, but the plan has {len(self.steps)} steps")
        return self


def update_plan(
    plan: Plan | None, *, steps: tuple[str, ...] | None, position: int | None, at_step: int
) -> Plan | None:
    """The plan after a decision that sent ``steps`` and ``position`` (either may be None).

    New steps replace the plan and start at step 1; sending the same steps again changes nothing.
    A position that names no step of the plan is ignored with a warning.
    """
    if steps and (plan is None or steps != plan.steps):
        revision = 1 if plan is None else plan.revision + 1
        plan = Plan(steps=steps, revision=revision, set_at_step=at_step)
    if position is None:
        return plan
    if plan is None or not 1 <= position <= len(plan.steps):
        logger.warning("ignoring plan step %d at step %d: not in the plan", position, at_step)
        return plan
    return plan.model_copy(update={"current": position})
