import logging
from typing import Any

import pytest
from pydantic import ValidationError

from browser_agent.decision import (
    SYSTEM_PROMPT,
    ActDecision,
    DecisionContext,
    InvalidDecisionError,
    Plan,
    StepRecord,
    decision_json_schema,
    parse_decision,
    render_context,
    render_plan,
    update_plan,
)
from browser_agent.observation import PageObservation, PageSignals

URL = "http://127.0.0.1:8765/search.html"
STEPS = ("Search for Ryzen", "Read the result count", "Report it")


def act(**fields: Any) -> dict[str, Any]:
    return {"kind": "act", "action": {"kind": "go_back"}, "reason": "x", **fields}


def context(**fields: Any) -> DecisionContext:
    page = PageObservation(
        document_id="doc-1",
        url=URL,
        title="Search",
        text="Search laptops",
        text_truncated=False,
        elements=(),
        interactive_total=0,
        interactive_visible=0,
        elements_truncated=False,
        signals=PageSignals(has_password_field=False, likely_captcha=False, captcha_markers=()),
    )
    return DecisionContext(
        **{"goal": "Find Ryzen laptops", "observation": page, "step": 1, "max_steps": 5, **fields}
    )


class TestUpdatePlan:
    def test_first_plan_starts_at_step_one(self) -> None:
        plan = update_plan(None, steps=STEPS, position=None, at_step=1)
        assert plan == Plan(steps=STEPS, current=1, revision=1, set_at_step=1)

    def test_position_moves_without_resending_the_plan(self) -> None:
        plan = update_plan(None, steps=STEPS, position=1, at_step=1)
        moved = update_plan(plan, steps=None, position=3, at_step=2)
        assert moved == Plan(steps=STEPS, current=3, revision=1, set_at_step=1)
        assert update_plan(moved, steps=None, position=2, at_step=3) is not None, "may go back"

    def test_new_steps_replace_the_plan_and_restart_it(self) -> None:
        plan = Plan(steps=STEPS, current=3, set_at_step=1)
        revised = update_plan(plan, steps=("Open the catalog",), position=None, at_step=4)
        assert revised == Plan(steps=("Open the catalog",), current=1, revision=2, set_at_step=4)

    def test_repeating_the_same_plan_is_not_a_revision(self) -> None:
        plan = Plan(steps=STEPS, current=2, set_at_step=1)
        assert update_plan(plan, steps=STEPS, position=None, at_step=2) == plan

    @pytest.mark.parametrize("steps", [None, ()])
    def test_a_run_without_a_plan_stays_without_one(self, steps: tuple[str, ...] | None) -> None:
        assert update_plan(None, steps=steps, position=None, at_step=1) is None

    @pytest.mark.parametrize("position", [0, -1, 4])
    def test_a_position_outside_the_plan_is_ignored_with_a_warning(
        self, position: int, caplog: pytest.LogCaptureFixture
    ) -> None:
        plan = Plan(steps=STEPS, current=2, set_at_step=1)
        with caplog.at_level(logging.WARNING):
            assert update_plan(plan, steps=None, position=position, at_step=2) == plan
            assert update_plan(None, steps=None, position=1, at_step=2) is None
        assert f"ignoring plan step {position} at step 2" in caplog.text

    def test_current_must_be_a_step_of_the_plan(self) -> None:
        with pytest.raises(ValidationError, match="the plan has 3 steps"):
            Plan(steps=STEPS, current=4, set_at_step=1)
        with pytest.raises(ValidationError):
            Plan(steps=(), set_at_step=1)


class TestPlanInDecisions:
    def test_plan_fields_are_optional_and_parsed(self) -> None:
        plain = parse_decision(act())
        assert isinstance(plain, ActDecision)
        assert (plain.plan, plain.plan_step) == (None, None)
        planned = parse_decision(act(plan=["  Search ", "Report"], plan_step=1))
        assert isinstance(planned, ActDecision)
        assert (planned.plan, planned.plan_step) == (("Search", "Report"), 1)

    def test_an_empty_plan_or_odd_position_does_not_cost_the_action(self) -> None:
        assert isinstance(parse_decision(act(plan=[], plan_step=99)), ActDecision)

    @pytest.mark.parametrize("plan", [["x"] * 11, ["  "], ["x" * 201], "search", [1]])
    def test_malformed_plans_are_invalid_answers(self, plan: object) -> None:
        with pytest.raises(InvalidDecisionError, match="plan"):
            parse_decision(act(plan=plan))

    def test_schema_and_system_prompt_tell_the_model_about_plans(self) -> None:
        schema: Any = decision_json_schema()
        properties = schema["$defs"]["ActDecision"]["properties"]
        assert properties["plan"]["anyOf"][0]["maxItems"] == 10
        assert "plan" not in schema["$defs"]["ActDecision"]["required"]
        assert '"plan_step"' in SYSTEM_PROMPT


class TestRenderPlan:
    def test_marks_the_current_step(self) -> None:
        plan = Plan(steps=STEPS, current=2, set_at_step=1)
        assert render_plan(plan) == (
            "Your plan (made at step 1; > marks the step you are on):\n"
            "  1. Search for Ryzen\n"
            "> 2. Read the result count\n"
            "  3. Report it"
        )

    def test_context_shows_the_plan_between_the_goal_and_the_history(self) -> None:
        plan = Plan(steps=STEPS, revision=2, set_at_step=3)
        text = render_context(context(plan=plan, step=4))
        assert (
            "Step 4 of at most 5.\n\nYour plan (revised at step 3; > marks the step you are on):"
        ) in text
        assert text.index("Report it") < text.index("Steps so far:")
        assert "The last step failed" not in text

    def test_only_a_failure_in_the_last_step_asks_to_rethink_the_plan(self) -> None:
        plan = Plan(steps=STEPS, set_at_step=1)
        failed = StepRecord(index=1, error="element_not_found: no e9", url=URL)
        worked = StepRecord(index=2, url=URL)
        nudge = "The last step failed. If the plan no longer fits, send a new one."
        assert nudge in render_context(context(plan=plan, history=(failed,), step=2))
        assert nudge not in render_context(context(plan=plan, history=(failed, worked), step=3))

    def test_without_a_plan_the_prompt_is_as_before(self) -> None:
        failed = StepRecord(index=1, error="element_not_found: no e9", url=URL)
        text = render_context(context(history=(failed,), step=2))
        assert text.startswith(
            "Goal: Find Ryzen laptops\nStep 2 of at most 5.\n\nSteps so far:\n1. invalid answer"
        )
        assert "plan" not in text
