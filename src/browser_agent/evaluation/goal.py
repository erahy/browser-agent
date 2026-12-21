"""Goal verification: check a model's ``finish`` claim against facts the goal requires.

A :class:`GoalCheck` lists what must be true when the goal is met: the final URL matches a
pattern, the final page shows certain text, the answer mentions certain text, and the structured
``finish.data`` holds certain values. :func:`verify_goal` checks each criterion against the claim
and the page the model saw when it finished, and returns a :class:`GoalVerdict`:

- ``met``: every criterion passed.
- ``not_met``: at least one criterion failed, or the run ended without a ``finish`` claim.
- ``unverifiable``: nothing failed, but a criterion could not be checked (no final observation,
  or text not found in a page text that was truncated).

The checks are deliberately literal (regex on the URL, case- and whitespace-insensitive
substrings, exact JSON equality on data). They verify facts a task author wrote down in advance;
they do not judge free-form answers.

Each failed or unverifiable criterion also carries ``feedback``: what went wrong, phrased without
the expected value, so it can be shown to the model after a rejected claim without handing it the
answer key (see ``docs/adr/0007-goal-verdict-recovery.md``).
"""

import re
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from browser_agent.observation.models import PageObservation

CriterionStatus = Literal["passed", "failed", "unverifiable"]
VerdictStatus = Literal["met", "not_met", "unverifiable"]

Texts = tuple[str, ...]


class GoalCheck(BaseModel):
    """Facts that must hold when the goal is met. At least one criterion is required."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    url_pattern: str | None = Field(
        default=None, description="Regular expression searched for in the final page URL."
    )
    page_text: Texts = Field(
        default=(), description="Texts the final page must show (case-insensitive)."
    )
    answer_text: Texts = Field(
        default=(), description="Texts the model's answer must contain (case-insensitive)."
    )
    data: dict[str, JsonValue] = Field(
        default_factory=dict, description="Keys ``finish.data`` must hold, with these values."
    )

    @model_validator(mode="after")
    def _valid_criteria(self) -> Self:
        if not (self.url_pattern or self.page_text or self.answer_text or self.data):
            raise ValueError("a goal check needs at least one criterion")
        if self.url_pattern is not None:
            try:
                re.compile(self.url_pattern)
            except re.error as error:
                raise ValueError(
                    f"url_pattern is not a valid regular expression: {error}"
                ) from error
        for text in (*self.page_text, *self.answer_text):
            if not text.strip():
                raise ValueError("expected texts must not be empty")
        return self


class CriterionResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    criterion: str = Field(description="What was checked, e.g. \"page shows '2 results'\".")
    status: CriterionStatus
    detail: str = Field(description='What was observed, e.g. "got 3".')
    feedback: str = Field(
        default="",
        description="For a failed or unverifiable criterion: what went wrong, without the "
        "expected value, so it can be shown to the decision model.",
    )


class GoalVerdict(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: VerdictStatus
    reason: str
    criteria: tuple[CriterionResult, ...] = ()

    @property
    def met(self) -> bool:
        return self.status == "met"

    @classmethod
    def no_claim(cls, run_status: str, run_reason: str) -> Self:
        """Verdict for a run that ended without the model claiming the goal was met."""
        return cls(
            status="not_met",
            reason=f"the run ended as {run_status} without a finish claim: {run_reason}",
        )


def verify_goal(
    check: GoalCheck,
    *,
    answer: str,
    data: dict[str, JsonValue],
    observation: PageObservation | None,
) -> GoalVerdict:
    """Check a ``finish`` claim (its answer and data) and the final page against ``check``."""
    results: list[CriterionResult] = []

    if check.url_pattern is not None:
        criterion = f"url matches /{check.url_pattern}/"
        if observation is None:
            results.append(_unverifiable(criterion, "no final page was observed"))
        elif re.search(check.url_pattern, observation.url):
            results.append(_passed(criterion, observation.url))
        else:
            results.append(
                _failed(
                    criterion,
                    f"final url is {observation.url}",
                    f"the final page ({observation.url}) is not the page the goal needs",
                )
            )

    for expected in check.page_text:
        criterion = f"page shows {expected!r}"
        if observation is None:
            results.append(_unverifiable(criterion, "no final page was observed"))
        elif _contains(observation.text, expected):
            results.append(_passed(criterion, "found on the final page"))
        elif observation.text_truncated:
            results.append(
                _unverifiable(
                    criterion,
                    "not in the observed text, which was truncated",
                    "a text the goal needs is not in the observed part of the final page",
                )
            )
        else:
            results.append(
                _failed(
                    criterion,
                    "not found on the final page",
                    "the final page does not show a text the goal needs",
                )
            )

    for expected in check.answer_text:
        criterion = f"answer mentions {expected!r}"
        if _contains(answer, expected):
            results.append(_passed(criterion, "found in the answer"))
        else:
            results.append(
                _failed(
                    criterion,
                    "not found in the answer",
                    "the answer does not mention a fact the goal needs",
                )
            )

    for key, expected_value in check.data.items():
        criterion = f"data[{key!r}] == {expected_value!r}"
        if key not in data:
            results.append(
                _failed(criterion, "key missing from the finish data", f"data has no {key!r} value")
            )
        elif _json_equal(data[key], expected_value):
            results.append(_passed(criterion, "value matches"))
        else:
            results.append(
                _failed(
                    criterion,
                    f"got {data[key]!r}",
                    f"data[{key!r}] has a wrong value: got {data[key]!r}",
                )
            )

    failed = [r for r in results if r.status == "failed"]
    unverifiable = [r for r in results if r.status == "unverifiable"]
    if failed:
        reason = f"{len(failed)} of {len(results)} criteria failed: " + "; ".join(
            r.criterion for r in failed
        )
        return GoalVerdict(status="not_met", reason=reason, criteria=tuple(results))
    if unverifiable:
        reason = f"{len(unverifiable)} of {len(results)} criteria could not be checked: " + (
            "; ".join(r.criterion for r in unverifiable)
        )
        return GoalVerdict(status="unverifiable", reason=reason, criteria=tuple(results))
    return GoalVerdict(
        status="met", reason=f"all {len(results)} criteria passed", criteria=tuple(results)
    )


def start_page_warning(check: GoalCheck, observation: PageObservation) -> str | None:
    """A warning when every criterion about the page already holds on the start page.

    Such criteria pass whatever the run does, so a ``met`` verdict proves less than it seems.
    None when the check has no page criterion or one of them does not hold yet. Text in a
    truncated page text that is not found counts as not holding.
    """
    held: list[str] = []
    if check.url_pattern is not None:
        if not re.search(check.url_pattern, observation.url):
            return None
        held.append(f"url matches /{check.url_pattern}/")
    for expected in check.page_text:
        if not _contains(observation.text, expected):
            return None
        held.append(f"page shows {expected!r}")
    if not held:
        return None
    return (
        "the start page already meets every page criterion of the goal check ("
        + "; ".join(held)
        + "), so they cannot show that the run reached its goal"
    )


def _normalize(text: str) -> str:
    return " ".join(text.split()).casefold()


def _contains(haystack: str, needle: str) -> bool:
    return _normalize(needle) in _normalize(haystack)


def _json_equal(actual: JsonValue, expected: JsonValue) -> bool:
    """Equality without Python's ``True == 1`` coercion; numbers compare by value."""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _json_equal(actual[key], expected[key]) for key in expected
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _json_equal(a, e) for a, e in zip(actual, expected, strict=True)
        )
    return actual == expected


def _passed(criterion: str, detail: str) -> CriterionResult:
    return CriterionResult(criterion=criterion, status="passed", detail=detail)


def _failed(criterion: str, detail: str, feedback: str) -> CriterionResult:
    return CriterionResult(criterion=criterion, status="failed", detail=detail, feedback=feedback)


def _unverifiable(criterion: str, detail: str, feedback: str | None = None) -> CriterionResult:
    return CriterionResult(
        criterion=criterion, status="unverifiable", detail=detail, feedback=feedback or detail
    )
