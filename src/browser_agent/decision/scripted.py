"""Deterministic decision model for tests and demo scenarios. It is not a language model.

:class:`ScriptedDecisionModel` replays a fixed list of steps in order. Agent ids (``e1``, ``e7``)
are assigned when a page is observed, so a script usually cannot know them in advance: a step can
be a function of the :class:`DecisionContext` that looks the element up in the current
observation, e.g. ``lambda ctx: act(fill(element_id(ctx, label="Keywords"), "Ryzen"))``.

Raw dicts go through :func:`parse_decision`, the same validation a real provider's output gets,
so a script can also produce invalid answers on purpose.
"""

from collections.abc import Callable, Iterable, Mapping

from pydantic import BaseModel, JsonValue

from browser_agent.decision.models import Decision, DecisionContext, parse_decision
from browser_agent.observation.models import InteractiveElement

type ScriptedAnswer = Decision | Mapping[str, JsonValue] | Exception
type ScriptedStep = ScriptedAnswer | Callable[[DecisionContext], ScriptedAnswer]


class ScriptExhaustedError(RuntimeError):
    """The scripted model was asked for more decisions than its script holds."""


class ScriptedDecisionModel:
    def __init__(self, steps: Iterable[ScriptedStep], *, name: str = "scripted") -> None:
        self._steps = list(steps)
        self._name = name
        self.calls: list[DecisionContext] = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def remaining(self) -> int:
        return len(self._steps) - len(self.calls)

    async def decide(self, context: DecisionContext) -> Decision:
        index = len(self.calls)
        self.calls.append(context)
        if index >= len(self._steps):
            raise ScriptExhaustedError(
                f"scripted model '{self._name}' has {len(self._steps)} step(s) "
                f"and was asked for decision {index + 1}"
            )
        step = self._steps[index]
        answer = step(context) if callable(step) else step
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, BaseModel):
            return answer
        return parse_decision(answer)


def element_id(
    context: DecisionContext | Iterable[InteractiveElement],
    *,
    name: str | None = None,
    label: str | None = None,
    placeholder: str | None = None,
    tag: str | None = None,
) -> str:
    """The agent id of the one element in the observation that matches every given field.

    Raises:
        LookupError: no element or more than one element matches.
    """
    criteria = {"name": name, "label": label, "placeholder": placeholder, "tag": tag}
    wanted = {key: value for key, value in criteria.items() if value is not None}
    if not wanted:
        raise ValueError("give at least one of name, label, placeholder or tag")
    elements = (
        context.observation.elements if isinstance(context, DecisionContext) else tuple(context)
    )
    matches = [
        element
        for element in elements
        if all(getattr(element, key) == value for key, value in wanted.items())
    ]
    if len(matches) != 1:
        found = [element.agent_id for element in matches]
        raise LookupError(f"expected one element matching {wanted}, found {found}")
    return matches[0].agent_id
