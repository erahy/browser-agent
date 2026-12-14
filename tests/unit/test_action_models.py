from typing import Any, get_args

import pytest
from pydantic import ValidationError

from browser_agent.actions import (
    FAILURE_ERRORS,
    HUMAN_INTERVENTION_KINDS,
    ActionFailure,
    ActionResult,
    ClickAction,
    FailureKind,
    FillAction,
    GoBackAction,
    NavigateAction,
    PressAction,
    ScrollAction,
    ScrollChange,
    ScrollPosition,
    SelectAction,
    WaitAction,
    WaitOutcome,
    parse_action,
)
from browser_agent.errors import (
    ActionFailedError,
    CaptchaBlockedError,
    ElementNotFoundError,
    HumanInterventionRequiredError,
    SensitiveInputBlockedError,
    StaleObservationError,
    WaitTimedOutError,
)


def test_parse_action_uses_kind_discriminator() -> None:
    action = parse_action({"kind": "fill", "agent_id": "e3", "text": "lumen"})
    assert isinstance(action, FillAction)
    assert action.target_id == "e3"

    scroll = parse_action({"kind": "scroll"})
    assert isinstance(scroll, ScrollAction)
    assert (scroll.direction, scroll.amount, scroll.target_id) == ("down", 600, None)

    assert parse_action({"kind": "go_back"}) == GoBackAction()


@pytest.mark.parametrize(
    "data",
    [
        {"kind": "teleport", "agent_id": "e1"},
        {"kind": "click"},
        {"kind": "click", "agent_id": "button-1"},
        {"kind": "click", "agent_id": "e0"},
        {"kind": "click", "agent_id": "e1", "force": True},
        {"kind": "select", "agent_id": "e1"},
        {"kind": "select", "agent_id": "e1", "value": "a", "label": "A"},
        {"kind": "scroll", "amount": 0},
        {"kind": "press", "key": ""},
        {"kind": "navigate", "url": "javascript:alert(1)"},
        {"kind": "navigate", "url": "/relative/path"},
        {"kind": "fill", "agent_id": "e1", "text": "x" * 5_001},
        {"kind": "wait", "timeout_ms": 0},
        {"kind": "wait", "timeout_ms": -1},
        {"kind": "wait", "timeout_ms": 60_001},
        {"kind": "wait", "timeout_ms": "soon"},
        {"kind": "wait", "text": ""},
        {"kind": "wait", "text": " \n "},
        {"kind": "wait", "text": "x" * 201},
        {"kind": "wait", "agent_id": "e1"},
        {"kind": "wait", "until": "captcha_solved"},
    ],
)
def test_invalid_actions_are_rejected(data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        parse_action(data)


def test_actions_are_frozen_and_serialisable() -> None:
    action = SelectAction(agent_id="e7", label="Brightline")
    with pytest.raises(ValidationError):
        action.label = "Northwind"  # type: ignore[misc]
    assert action.model_dump() == {
        "kind": "select",
        "agent_id": "e7",
        "value": None,
        "label": "Brightline",
    }
    assert parse_action(action.model_dump()) == action
    assert NavigateAction(url="https://example.test/a").target_id is None
    assert PressAction(key="Escape").target_id is None


def test_every_failure_kind_maps_to_its_own_error_class() -> None:
    assert set(FAILURE_ERRORS) == set(get_args(FailureKind))
    assert len(set(FAILURE_ERRORS.values())) == len(FAILURE_ERRORS)
    for kind, error in FAILURE_ERRORS.items():
        assert issubclass(error, ActionFailedError)
        assert error.failure_kind == kind
        human = issubclass(error, HumanInterventionRequiredError)
        assert human == (kind in HUMAN_INTERVENTION_KINDS)
    assert issubclass(StaleObservationError, ElementNotFoundError)


def test_failure_round_trips_through_the_error() -> None:
    error = SensitiveInputBlockedError(
        "Cannot fill e4: password.", action_kind="fill", agent_id="e4"
    )

    failure = ActionFailure.from_error(error)

    assert failure == ActionFailure(
        kind="sensitive_input_blocked", message="Cannot fill e4: password.", agent_id="e4"
    )
    assert failure.human_intervention_required
    rebuilt = failure.to_error("fill")
    assert type(rebuilt) is SensitiveInputBlockedError
    assert (str(rebuilt), rebuilt.action_kind, rebuilt.agent_id) == (str(error), "fill", "e4")


def test_unregistered_error_class_has_no_failure_kind() -> None:
    with pytest.raises(TypeError):
        ActionFailure.from_error(HumanInterventionRequiredError("x", action_kind="click"))


def _result(**overrides: Any) -> ActionResult:
    fields: dict[str, Any] = {
        "action": ClickAction(agent_id="e2"),
        "success": True,
        "url_before": "http://127.0.0.1/a",
        "url_after": "http://127.0.0.1/a",
        "navigated": False,
        "duration_ms": 12,
    }
    fields.update(overrides)
    return ActionResult.model_validate(fields)


def test_result_success_and_error_are_consistent() -> None:
    _result().raise_for_error()
    failure = ActionFailure(kind="captcha_blocked", message="CAPTCHA", agent_id="e2")
    with pytest.raises(ValidationError):
        _result(error=failure)
    with pytest.raises(ValidationError):
        _result(success=False)

    failed = _result(success=False, error=failure)
    assert failed.human_intervention_required
    with pytest.raises(CaptchaBlockedError) as info:
        failed.raise_for_error()
    assert info.value.action_kind == "click"


def test_result_json_round_trip_keeps_the_action_type() -> None:
    result = _result(
        action=ScrollAction(direction="up", amount=100),
        scroll=ScrollChange(before=ScrollPosition(x=0, y=300), after=ScrollPosition(x=0, y=200)),
    )

    restored = ActionResult.model_validate_json(result.model_dump_json())

    assert restored == result
    assert isinstance(restored.action, ScrollAction)
    assert restored.scroll is not None
    assert restored.scroll.moved


def test_wait_action_defaults_and_text_normalisation() -> None:
    blind = parse_action({"kind": "wait"})
    assert isinstance(blind, WaitAction)
    assert (blind.timeout_ms, blind.text, blind.target_id) == (2_000, None, None)

    for_text = parse_action({"kind": "wait", "timeout_ms": 60_000, "text": "  2\n results "})
    assert for_text == WaitAction(timeout_ms=60_000, text="2 results")
    assert for_text.model_dump() == {"kind": "wait", "timeout_ms": 60_000, "text": "2 results"}
    assert parse_action(for_text.model_dump()) == for_text


def test_a_timed_out_wait_is_an_ordinary_failure_not_a_human_hand_off() -> None:
    error = WaitTimedOutError("Cannot wait: no text.", action_kind="wait")
    failure = ActionFailure.from_error(error)

    assert failure == ActionFailure(kind="wait_timed_out", message="Cannot wait: no text.")
    assert not failure.human_intervention_required
    assert type(failure.to_error("wait")) is WaitTimedOutError


def test_wait_result_round_trips_with_its_outcome() -> None:
    action = WaitAction(timeout_ms=9_000, text="2 results")
    outcome = WaitOutcome(timeout_ms=5_000, capped=True, waited_ms=5_004, condition_met=False)
    failure = ActionFailure(kind="wait_timed_out", message="Cannot wait: no text.")
    result = _result(action=action, success=False, error=failure, wait=outcome)

    restored = ActionResult.model_validate_json(result.model_dump_json())

    assert restored == result
    assert isinstance(restored.action, WaitAction)
    assert restored.wait == outcome
    assert not restored.human_intervention_required
    with pytest.raises(WaitTimedOutError):
        restored.raise_for_error()
