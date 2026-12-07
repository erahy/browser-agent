import asyncio
from typing import Any

import pytest

from browser_agent.actions import ActionResult, ClickAction, FillAction
from browser_agent.decision import (
    ActDecision,
    AskHumanDecision,
    DecisionContext,
    FinishDecision,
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

    def test_failed_step_is_shown_as_failed(self) -> None:
        step = StepRecord(index=1, error="element_not_found: no e999", url=URL)
        text = render_context(context(history=(step,), step=2))
        assert "1. invalid answer\n   failed: element_not_found: no e999" in text


def test_steps_left_counts_the_step_being_decided() -> None:
    assert context(step=1, max_steps=5).steps_left == 5
    assert context(step=5, max_steps=5).steps_left == 1
