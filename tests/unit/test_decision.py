import asyncio
from typing import Any

import pytest

from browser_agent.actions import (
    ActionFailure,
    ActionResult,
    ClickAction,
    FillAction,
    WaitAction,
    WaitOutcome,
)
from browser_agent.decision import (
    SYSTEM_PROMPT,
    ActDecision,
    AskHumanDecision,
    DecisionContext,
    FinishDecision,
    HumanHandoff,
    InvalidDecisionError,
    ScriptedDecisionModel,
    ScriptExhaustedError,
    StepRecord,
    decision_json_schema,
    element_id,
    parse_decision,
    render_context,
    render_element,
    render_observation,
)
from browser_agent.evaluation import GoalCheck, GoalVerdict, verify_goal
from browser_agent.observation import InteractiveElement, PageObservation, PageSignals

URL = "http://127.0.0.1:8765/search.html"


def element(agent_id: str, **overrides: Any) -> InteractiveElement:
    fields: dict[str, Any] = {
        "agent_id": agent_id,
        "tag": "input",
        "role": "textbox",
        "name": f"Field {agent_id}",
        "label": None,
        "placeholder": None,
        "input_type": "text",
        "href": None,
        "value": "",
        "value_masked": False,
        "checked": None,
        "visible": True,
        "in_viewport": True,
        "enabled": True,
    }
    fields.update(overrides)
    return InteractiveElement.model_validate(fields)


def observation(*elements: InteractiveElement, **overrides: Any) -> PageObservation:
    fields: dict[str, Any] = {
        "document_id": "doc-1",
        "url": URL,
        "title": "Search",
        "text": "Search laptops 6 results",
        "text_truncated": False,
        "elements": elements,
        "interactive_total": len(elements),
        "interactive_visible": len(elements),
        "elements_truncated": False,
        "signals": PageSignals(has_password_field=False, likely_captcha=False, captcha_markers=()),
    }
    fields.update(overrides)
    return PageObservation.model_validate(fields)


def context(*elements: InteractiveElement, **overrides: Any) -> DecisionContext:
    fields: dict[str, Any] = {
        "goal": "Find Ryzen laptops",
        "observation": observation(*elements),
        "step": 1,
        "max_steps": 5,
    }
    fields.update(overrides)
    return DecisionContext.model_validate(fields)


class TestParseDecision:
    def test_act_decision_carries_a_typed_action(self) -> None:
        decision = parse_decision(
            {
                "kind": "act",
                "action": {"kind": "fill", "agent_id": "e4", "text": "Ryzen"},
                "reason": "type the keyword",
            }
        )
        assert isinstance(decision, ActDecision)
        assert decision.action == FillAction(agent_id="e4", text="Ryzen")

    def test_act_decision_with_a_wait(self) -> None:
        decision = parse_decision(
            {
                "kind": "act",
                "action": {"kind": "wait", "text": "results", "timeout_ms": 3000},
                "reason": "the list is still loading",
            }
        )
        assert isinstance(decision, ActDecision)
        assert decision.action == WaitAction(text="results", timeout_ms=3_000)

    def test_finish_and_ask_human(self) -> None:
        finish = parse_decision({"kind": "finish", "answer": "2 found", "data": {"n": 2}})
        assert finish == FinishDecision(answer="2 found", data={"n": 2})
        ask = parse_decision({"kind": "ask_human", "reason": "login needed"})
        assert ask == AskHumanDecision(reason="login needed")

    @pytest.mark.parametrize(
        ("raw", "fragment"),
        [
            ({"kind": "act", "action": {"kind": "click"}, "reason": "x"}, "agent_id"),
            ({"kind": "act", "action": {"kind": "click", "agent_id": "e1"}}, "reason"),
            ({"kind": "act", "action": {"kind": "teleport"}, "reason": "x"}, "teleport"),
            (
                {"kind": "act", "action": {"kind": "wait", "timeout_ms": 600_000}, "reason": "x"},
                "action.wait.timeout_ms",
            ),
            ({"kind": "finish", "answer": ""}, "answer"),
            ({"kind": "finish", "answer": "ok", "confidence": 1}, "confidence"),
            ({"kind": "celebrate"}, "celebrate"),
            ("click e1", "<root>"),
        ],
    )
    def test_invalid_answers_raise_with_readable_errors(self, raw: object, fragment: str) -> None:
        with pytest.raises(InvalidDecisionError) as caught:
            parse_decision(raw)
        assert caught.value.raw == raw
        assert fragment in str(caught.value)

    def test_json_schema_lists_the_three_kinds(self) -> None:
        schema = decision_json_schema()
        assert set(schema["discriminator"]["mapping"]) == {  # type: ignore[call-overload,index]
            "act",
            "finish",
            "ask_human",
        }

    def test_json_schema_describes_the_wait_action_and_its_bounds(self) -> None:
        schema: Any = decision_json_schema()
        wait = schema["$defs"]["WaitAction"]
        assert wait["properties"]["kind"]["const"] == "wait"
        assert wait["properties"]["timeout_ms"]["maximum"] == 60_000
        assert wait["properties"]["timeout_ms"]["exclusiveMinimum"] == 0
        assert "text" not in wait.get("required", [])
        assert "never waits on a page that shows a CAPTCHA" in wait["description"]
        action = schema["$defs"]["ActDecision"]["properties"]["action"]
        assert action["discriminator"]["mapping"]["wait"] == "#/$defs/WaitAction"

    def test_system_prompt_says_when_to_wait_and_that_it_is_no_bypass(self) -> None:
        assert "use the wait action" in SYSTEM_PROMPT
        assert "waiting does not get you past a CAPTCHA or a login" in SYSTEM_PROMPT


class TestScriptedDecisionModel:
    def test_replays_in_order_resolving_functions_of_the_context(self) -> None:
        ctx = context(element("e4", name="Keywords"))
        model = ScriptedDecisionModel(
            [
                lambda c: ActDecision(
                    action=ClickAction(agent_id=element_id(c, name="Keywords")), reason="focus"
                ),
                {"kind": "finish", "answer": "done"},
            ]
        )
        first = asyncio.run(model.decide(ctx))
        assert isinstance(first, ActDecision)
        assert first.action == ClickAction(agent_id="e4")
        assert asyncio.run(model.decide(ctx)) == FinishDecision(answer="done")
        assert model.calls == [ctx, ctx]
        assert model.remaining == 0

    def test_raw_answers_are_validated_and_exceptions_raised(self) -> None:
        model = ScriptedDecisionModel([{"kind": "act"}, RuntimeError("provider down")])
        with pytest.raises(InvalidDecisionError):
            asyncio.run(model.decide(context()))
        with pytest.raises(RuntimeError, match="provider down"):
            asyncio.run(model.decide(context()))
        with pytest.raises(ScriptExhaustedError, match="asked for decision 3"):
            asyncio.run(model.decide(context()))


class TestElementId:
    def test_matches_every_given_field(self) -> None:
        elements = [
            element("e1", name="Search", tag="a"),
            element("e2", name="Search", tag="button"),
        ]
        assert element_id(elements, name="Search", tag="button") == "e2"

    def test_none_or_several_matches_raise(self) -> None:
        elements = [element("e1", name="Search"), element("e2", name="Search")]
        with pytest.raises(LookupError, match=r"\['e1', 'e2'\]"):
            element_id(elements, name="Search")
        with pytest.raises(LookupError, match=r"\[\]"):
            element_id(elements, name="Buy")
        with pytest.raises(ValueError, match="at least one"):
            element_id(elements)


def handoff(*, after_step: int, outcome: str = "resumed") -> HumanHandoff:
    return HumanHandoff.model_validate(
        {
            "after_step": after_step,
            "reason": "a login form is shown",
            "url": URL,
            "outcome": outcome,
            "resumed_url": f"{URL}?code=secret",
            "waited_ms": 5,
        }
    )


class TestRendering:
    def test_element_line_shows_what_a_model_needs(self) -> None:
        line = render_element(
            element(
                "e4",
                input_type="search",
                role="searchbox",
                name="Keywords",
                label="Keywords",
                placeholder="Model or processor",
                value="Ryzen",
            )
        )
        assert line == (
            '[e4] input type=search role=searchbox "Keywords" '
            'placeholder="Model or processor" value="Ryzen"'
        )

    def test_masked_disabled_and_off_screen_state(self) -> None:
        secret = element(
            "e2",
            input_type="password",
            name="Password",
            value="********",
            value_masked=True,
            enabled=False,
            in_viewport=False,
        )
        line = render_element(secret)
        assert "value=(masked)" in line
        assert "********" not in line
        assert line.endswith("disabled (off-screen)")
        box = render_element(element("e3", input_type="checkbox", name="In stock", checked=False))
        assert "unchecked" in box

    def test_observation_with_signals_truncation_and_no_elements(self) -> None:
        page = observation(
            text="x" * 50,
            elements_truncated=True,
            interactive_visible=3,
            signals=PageSignals(
                has_password_field=True, likely_captcha=True, captcha_markers=(".g-recaptcha",)
            ),
        )
        text = render_observation(page, max_text_chars=10)
        assert "Warning: this page appears to contain a CAPTCHA." in text
        assert "Note: this page has a password field" in text
        assert "x" * 10 + " [...]" in text
        assert "x" * 11 not in text
        assert "(none)" in text
        assert "(and 3 more not listed; scroll to see them)" in text

    def test_context_shows_goal_budget_and_recent_history(self) -> None:
        click = ActDecision(action=ClickAction(agent_id="e9"), reason="open the result")
        result = ActionResult(
            action=click.action,
            success=True,
            url_before=URL,
            url_after=URL,
            navigated=False,
            duration_ms=3,
        )
        history = (
            StepRecord(index=1, error="invalid decision: reason: Field required", url=URL),
            StepRecord(index=2, decision=click, result=result, url=URL),
            StepRecord(
                index=3,
                decision=click,
                result=result,
                changes=("URL changed from a to b",),
                url=URL,
            ),
        )
        text = render_context(context(history=history, step=4), history_steps=2)

        assert text.startswith("Goal: Find Ryzen laptops\nStep 4 of at most 5.")
        assert "(1 earlier step(s) omitted)" in text
        assert "invalid decision" not in text
        assert '2. {"agent_id": "e9", "kind": "click"} (open the result)' in text
        assert "   - nothing visible changed" in text
        assert "   - URL changed from a to b" in text
        assert f"Current page:\nURL: {URL}\nTitle: Search" in text

    def test_a_hand_off_is_shown_where_it_happened_in_every_later_prompt(self) -> None:
        history = tuple(StepRecord(index=i, error=f"error {i}", url=URL) for i in range(1, 4))
        after_first = (handoff(after_step=1),)

        lines = render_context(context(history=history, handoffs=after_first, step=4)).splitlines()
        (shown,) = [n for n, line in enumerate(lines) if "A person took over here" in line]
        assert lines.index("1. invalid answer") < shown < lines.index("2. invalid answer")
        assert "a login form is shown" in lines[shown]
        assert "do not try to do that part again or say that you did it" in lines[shown]
        assert "code=secret" not in lines[shown]

        windowed = render_context(
            context(history=history, handoffs=after_first, step=4), history_steps=1
        )
        assert "(2 earlier step(s) omitted)\n(A person took over here" in windowed

    def test_a_hand_off_on_the_start_page_comes_before_any_step(self) -> None:
        text = render_context(context(handoffs=(handoff(after_step=0),)))
        assert "Steps so far:\n(A person took over here" in text
        assert "(none)" not in text.split("Current page:")[0]

    def test_start_page_notes_come_first_and_survive_omitted_steps(self) -> None:
        notes = ("Dialog (alert) opened and was dismissed; it said 'code K7'",)
        first = render_context(context(start_notes=notes, handoffs=(handoff(after_step=0),)))
        assert f"Steps so far:\nWhen the start page opened:\n- {notes[0]}\n(A person took" in first
        assert "(none)" not in first.split("Current page:")[0]

        history = tuple(StepRecord(index=i, error=f"error {i}", url=URL) for i in range(1, 4))
        later = render_context(context(start_notes=notes, history=history, step=4), history_steps=1)
        assert f"- {notes[0]}\n(2 earlier step(s) omitted)\n3. invalid answer" in later

    @pytest.mark.parametrize("outcome", ["still_blocked", "stopped"])
    def test_only_completed_hand_offs_are_shown(self, outcome: str) -> None:
        text = render_context(context(handoffs=(handoff(after_step=0, outcome=outcome),)))
        assert "A person took over" not in text

    def test_wait_steps_show_what_was_waited_for_and_how_it_ended(self) -> None:
        wait = ActDecision(
            action=WaitAction(text="results", timeout_ms=3_000), reason="still loading"
        )
        fields: dict[str, Any] = {
            "action": wait.action,
            "url_before": URL,
            "url_after": URL,
            "navigated": False,
            "duration_ms": 3_010,
        }
        timed_out = ActionResult(
            **fields,
            success=False,
            error=ActionFailure(kind="wait_timed_out", message="Cannot wait: no text."),
            wait=WaitOutcome(timeout_ms=3_000, capped=False, waited_ms=3_004, condition_met=False),
        )
        seen = ActionResult(
            **fields,
            success=True,
            wait=WaitOutcome(timeout_ms=3_000, capped=False, waited_ms=412, condition_met=True),
        )
        history = (
            StepRecord(
                index=1,
                decision=wait,
                result=timed_out,
                error="wait_timed_out: Cannot wait: no text.",
                url=URL,
            ),
            StepRecord(
                index=2,
                decision=wait,
                result=seen,
                changes=("Waited 412 ms until the page showed 'results'",),
                url=URL,
            ),
        )
        text = render_context(context(history=history, step=3))

        assert (
            '1. {"kind": "wait", "text": "results", "timeout_ms": 3000} (still loading)\n'
            "   failed: wait_timed_out: Cannot wait: no text.\n"
            '2. {"kind": "wait", "text": "results", "timeout_ms": 3000} (still loading)\n'
            "   - Waited 412 ms until the page showed 'results'"
        ) in text

    def test_failed_step_is_shown_as_failed(self) -> None:
        step = StepRecord(index=1, error="element_not_found: no e999", url=URL)
        text = render_context(context(history=(step,), step=2))
        assert "1. invalid answer\n   failed: element_not_found: no e999" in text


def rejected_claim(index: int = 1) -> StepRecord:
    claim = FinishDecision(answer="3 Ryzen laptops", data={"count": 3})
    check = GoalCheck(
        url_pattern=r"q=Ryzen", page_text=("Lumen 13", "Lumen 15 Studio"), data={"count": 2}
    )
    verdict = verify_goal(check, answer=claim.answer, data=claim.data, observation=observation())
    assert verdict.status == "not_met"
    return StepRecord(
        index=index,
        decision=claim,
        error="finish claim rejected by the goal check: 4 of 4 criteria not met",
        url=URL,
        goal_check=verdict,
    )


class TestRejectedFinish:
    def test_rejected_finish_is_a_failed_finish_step(self) -> None:
        assert rejected_claim().rejected_finish
        accepted = StepRecord(index=1, decision=FinishDecision(answer="done"), url=URL)
        assert not accepted.rejected_finish
        assert not StepRecord(index=1, error="invalid decision", url=URL).rejected_finish

    def test_context_points_at_the_latest_rejected_claim(self) -> None:
        click = ActDecision(action=ClickAction(agent_id="e9"), reason="open the result")
        history = (
            rejected_claim(1),
            rejected_claim(2),
            StepRecord(index=3, decision=click, url=URL),
        )
        assert context(history=history, step=4).rejected_finish == history[1]
        assert context(history=history[2:], step=4).rejected_finish is None

    def test_prompt_shows_the_rejected_claim_and_why_without_expected_values(self) -> None:
        text = render_context(context(history=(rejected_claim(),), step=2))

        assert (
            '1. finish {"answer": "3 Ryzen laptops", "data": {"count": 3}}\n'
            "   failed: finish claim rejected by the goal check: 4 of 4 criteria not met"
        ) in text
        assert (
            "Your finish claim at step 1 was rejected: the goal is not met yet.\n"
            f"- the final page ({URL}) is not the page the goal needs\n"
            "- the final page does not show a text the goal needs\n"
            "- data['count'] has a wrong value: got 3\n"
            "Keep working on the goal and finish again once the current page shows the result.\n"
            "\nCurrent page:"
        ) in text
        assert "Ryzen" not in text.split("Your finish claim")[1].split("Current page:")[0]
        assert "Lumen" not in text.split("Current page:")[0]
        assert "== 2" not in text

    def test_rejection_stays_visible_after_the_step_leaves_the_history_window(self) -> None:
        click = ActDecision(action=ClickAction(agent_id="e9"), reason="open the result")
        later = tuple(StepRecord(index=i, decision=click, url=URL) for i in range(2, 5))
        text = render_context(context(history=(rejected_claim(), *later), step=5), history_steps=2)
        assert "(2 earlier step(s) omitted)" in text
        assert "Your finish claim at step 1 was rejected" in text

    def test_no_rejection_section_without_a_rejected_claim(self) -> None:
        assert "rejected" not in render_context(context())

    def test_step_record_with_goal_check_round_trips_through_json(self) -> None:
        step = rejected_claim()
        restored = StepRecord.model_validate_json(step.model_dump_json())
        assert restored == step
        assert restored.goal_check is not None
        assert isinstance(restored.goal_check, GoalVerdict)
        assert restored.rejected_finish


def test_steps_left_counts_the_step_being_decided() -> None:
    assert context(step=1, max_steps=5).steps_left == 5
    assert context(step=5, max_steps=5).steps_left == 1
