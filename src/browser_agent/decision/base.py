"""The vendor-neutral contract between the agent loop and whatever chooses its next step."""

from typing import Protocol

from browser_agent.decision.models import Decision, DecisionContext


class DecisionModel(Protocol):
    """Chooses the agent's next step.

    Implementations return a validated :data:`Decision` or raise
    :class:`~browser_agent.decision.models.InvalidDecisionError` when the underlying model's
    answer does not validate. Any other exception (network, auth, rate limit) means the model is
    unavailable and ends the run.
    """

    @property
    def name(self) -> str: ...

    async def decide(self, context: DecisionContext) -> Decision: ...
