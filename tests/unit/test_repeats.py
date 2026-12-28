"""What counts as repeating a step, without a browser: observations and results are made up."""

import pytest

from browser_agent.actions import ActionResult, ClickAction, FillAction, WaitAction
from browser_agent.actions.models import (
    Action,
    ActionFailure,
    ScrollAction,
    ScrollChange,
    ScrollPosition,
)
from browser_agent.agent.repeats import RepeatTracker
from browser_agent.decision import ActDecision, DecisionContext, StepRecord, render_context
from browser_agent.observation import PageObservation, PageSignals

CLICK = ClickAction(agent_id="e1")
OTHER = ClickAction(agent_id="e2")


def page(name: str = "a", *, text: str = "hello", document: str = "doc-1") -> PageObservation:
    return PageObservation(
        document_id=document,
        url=f"http://127.0.0.1:8000/{name}.html",
        title=name,
        text=text,
        text_truncated=False,
        elements=(),
        interactive_total=0,
        interactive_visible=0,
        elements_truncated=False,
        signals=PageSignals(has_password_field=False, likely_captcha=False, captcha_markers=()),
    )


def result(action: Action, *, failed: bool = False, moved: bool | None = None) -> ActionResult:
    top = ScrollPosition(x=0, y=0)
    after = ScrollPosition(x=0, y=600 if moved else 0)
    return ActionResult(
        action=action,
        success=not failed,
        error=ActionFailure(kind="element_not_found", message="gone") if failed else None,
        url_before="http://127.0.0.1:8000/a.html",
        url_after="http://127.0.0.1:8000/a.html",
        navigated=False,
        scroll=None if moved is None else ScrollChange(before=top, after=after),
        duration_ms=1,
    )


def test_the_same_action_on_the_same_page_repeats_the_first_step_that_did_it() -> None:
    tracker = RepeatTracker()
    assert [tracker.note(i, CLICK, page(), result(CLICK)) for i in (1, 2, 3)] == [None, 1, 1]
    assert tracker.in_a_row == 2


@pytest.mark.parametrize(
    ("action", "observed"),
    [(OTHER, page()), (CLICK, page("b")), (CLICK, page(text="hello again"))],
    ids=["other action", "other page", "other text"],
)
def test_anything_new_is_not_a_repeat_and_clears_the_count(
    action: Action, observed: PageObservation
) -> None:
    tracker = RepeatTracker()
    tracker.note(1, CLICK, page(), result(CLICK))
    tracker.note(2, CLICK, page(), result(CLICK))
    assert tracker.note(3, action, observed, result(action)) is None
    assert tracker.in_a_row == 0


def test_a_cycle_between_two_pages_is_noticed_although_each_page_is_loaded_again() -> None:
    tracker = RepeatTracker()
    visits = [page("ab"[i % 2], document=f"doc-{i}") for i in range(5)]
    noted = [tracker.note(i, CLICK, seen, result(CLICK)) for i, seen in enumerate(visits, start=1)]
    assert noted == [None, None, 1, 2, 1]
    assert tracker.in_a_row == 3


@pytest.mark.parametrize(
    ("action", "outcome"),
    [
        (WaitAction(timeout_ms=100), result(WaitAction(timeout_ms=100))),
        (ScrollAction(), result(ScrollAction(), moved=True)),
        (OTHER, result(OTHER, failed=True)),
    ],
    ids=["wait", "scroll that moved", "failed step"],
)
def test_neutral_steps_neither_repeat_nor_clear_the_count(
    action: Action, outcome: ActionResult
) -> None:
    tracker = RepeatTracker()
    tracker.note(1, CLICK, page(), result(CLICK))
    tracker.note(2, CLICK, page(), result(CLICK))
    assert [tracker.note(i, action, page(), outcome) for i in (3, 4)] == [None, None]
    assert tracker.in_a_row == 1


def test_a_scroll_at_the_end_of_the_page_is_a_repeat() -> None:
    tracker = RepeatTracker()
    stuck = result(ScrollAction(), moved=False)
    assert [tracker.note(i, ScrollAction(), page(), stuck) for i in (1, 2)] == [None, 1]


def test_reset_forgets_earlier_steps() -> None:
    tracker = RepeatTracker()
    tracker.note(1, CLICK, page(), result(CLICK))
    tracker.note(2, CLICK, page(), result(CLICK))
    tracker.reset()
    assert tracker.in_a_row == 0
    assert tracker.note(3, CLICK, page(), result(CLICK)) is None


def test_typed_text_is_not_kept() -> None:
    tracker = RepeatTracker()
    fill = FillAction(agent_id="e1", text="typed-by-the-model")
    tracker.note(1, fill, page(), result(fill))
    assert "typed-by-the-model" not in repr(vars(tracker))


def test_the_prompt_points_at_the_repeat_only_right_after_it() -> None:
    def step(index: int, repeat_of: int | None) -> StepRecord:
        return StepRecord(
            index=index,
            decision=ActDecision(action=CLICK, reason="try it"),
            result=result(CLICK),
            url="http://127.0.0.1:8000/a.html",
            repeat_of=repeat_of,
        )

    def prompt(*history: StepRecord) -> str:
        return render_context(
            DecisionContext(goal="g", observation=page(), history=history, step=4, max_steps=9)
        )

    after_repeat = prompt(step(1, None), step(2, 1))
    assert "   - same action on the same page as step 1" in after_repeat
    assert "You are going in circles: step 2 did the same thing on the same page as step 1." in (
        after_repeat
    )
    moved_on = prompt(step(1, None), step(2, 1), step(3, None))
    assert "same action on the same page as step 1" in moved_on
    assert "going in circles" not in moved_on
