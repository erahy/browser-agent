from typing import Any

import pytest

from browser_agent.actions import (
    ActionResult,
    CheckAction,
    ClickAction,
    FillAction,
    WaitAction,
    WaitOutcome,
    verify_action,
)
from browser_agent.actions.models import Action, ActionFailure
from browser_agent.browser import DialogEvent
from browser_agent.observation import InteractiveElement, PageObservation, PageSignals

URL = "http://127.0.0.1:8765/index.html"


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


def observation(
    *elements: InteractiveElement,
    document_id: str = "doc-1",
    url: str = URL,
    title: str = "Catalog",
    text: str = "6 laptops",
) -> PageObservation:
    return PageObservation(
        document_id=document_id,
        url=url,
        title=title,
        text=text,
        text_truncated=False,
        elements=elements,
        interactive_total=len(elements),
        interactive_visible=len(elements),
        elements_truncated=False,
        signals=PageSignals(has_password_field=False, likely_captcha=False, captcha_markers=()),
    )


def result(action: Action, *, url_after: str = URL, **overrides: Any) -> ActionResult:
    fields: dict[str, Any] = {
        "action": action,
        "success": True,
        "url_before": URL,
        "url_after": url_after,
        "navigated": url_after != URL,
        "duration_ms": 5,
    }
    fields.update(overrides)
    return ActionResult.model_validate(fields)


def test_nothing_changed() -> None:
    page = observation(element("e1"), element("e2"))
    action = ClickAction(agent_id="e1")

    verification = verify_action(action, result(action), page, page)

    assert verification.page_changed is False
    assert verification.changes == ()
    assert verification.target is not None
    assert verification.target.present_after
    assert verification.target.value_matches is None


def test_fill_reports_value_match_with_observed_whitespace() -> None:
    before = observation(element("e1"), element("e2"))
    after = observation(element("e1", value="lumen 15"), element("e2"))
    action = FillAction(agent_id="e1", text="  lumen\n 15 ")

    verification = verify_action(action, result(action), before, after)

    assert verification.values_changed == ("e1",)
    assert verification.target is not None
    assert verification.target.expected_value == "lumen 15"
    assert verification.target.value_matches is True
    assert verification.changes == ("Value of e1 textbox 'Field e1' changed from '' to 'lumen 15'",)


def test_masked_fill_is_not_compared_or_echoed() -> None:
    before = observation(element("e1", value="", value_masked=True))
    after = observation(element("e1", value="********", value_masked=True))
    action = FillAction(agent_id="e1", text="secret-text")

    verification = verify_action(action, result(action), before, after)

    assert verification.target is not None
    assert verification.target.value_masked
    assert verification.target.expected_value is None
    assert verification.target.value_matches is None
    assert "secret-text" not in verification.model_dump_json()


def test_check_and_element_changes() -> None:
    box = {"tag": "input", "role": "checkbox", "input_type": "checkbox", "value": None}
    before = observation(
        element("e1", checked=False, **box),
        element("e2", checked=False, **box),
        element("e3", role="button", enabled=False),
    )
    after = observation(
        element("e1", checked=True, **box),
        element("e2", checked=False, **box),
        element("e3", role="button", enabled=True),
        element("e9", role="button", name="Clear"),
        text="6 laptops 1 selected",
    )
    action = CheckAction(agent_id="e1")

    verification = verify_action(action, result(action), before, after)

    assert verification.checked_changed == ("e1",)
    assert verification.enabled_changed == ("e3",)
    assert verification.elements_added == ("e9",)
    assert verification.elements_removed == ()
    assert verification.text_changed
    assert verification.target is not None
    assert verification.target.checked_matches is True
    assert "Now checked: e1 checkbox 'Field e1'" in verification.changes


def test_new_document_skips_element_comparison() -> None:
    before = observation(element("e1"), element("e2"))
    after = observation(
        element("e1", name="Other"),
        document_id="doc-2",
        url=URL.replace("index", "search"),
        title="Search",
    )
    action = ClickAction(agent_id="e2")
    dialog = DialogEvent(
        dialog_type="alert", message="Hi", default_value="", page_url=URL, response="dismissed"
    )

    verification = verify_action(
        action, result(action, url_after=after.url, dialogs=(dialog,)), before, after
    )

    assert verification.new_document
    assert verification.url_changed
    assert verification.title_changed
    assert verification.target is None
    assert verification.elements_removed == ()
    assert verification.new_dialogs == 1
    assert verification.changes[0] == "A new document was loaded (element ids restarted)"
    assert "Dialog (alert) opened and was dismissed; it said 'Hi'" in verification.changes


@pytest.mark.parametrize(
    ("message", "described"),
    [
        ("Line one\n\n  line two", "it said 'Line one line two'"),
        ("  ", "it had no text"),
        ("x" * 301, f"it said '{'x' * 300} [...]'"),
    ],
)
def test_dialog_text_is_one_line_of_limited_length(message: str, described: str) -> None:
    page = observation(element("e1"))
    action = ClickAction(agent_id="e1")
    dialog = DialogEvent(
        dialog_type="confirm",
        message=message,
        default_value="",
        page_url=URL,
        response="dismissed",
    )
    verification = verify_action(action, result(action, dialogs=(dialog,)), page, page)
    assert verification.changes == (f"Dialog (confirm) opened and was dismissed; {described}",)


@pytest.mark.parametrize(
    ("status", "described"),
    [
        (200, None),
        (304, None),
        (404, "404 (Not Found)"),
        (503, "503 (Service Unavailable)"),
        (599, "599"),
    ],
)
def test_an_http_error_page_is_named_as_one(status: int, described: str | None) -> None:
    page = observation(element("e1"))
    action = ClickAction(agent_id="e1")
    verification = verify_action(action, result(action, http_status=status), page, page)
    assert verification.changes == (
        ()
        if described is None
        else (
            f"The server answered with HTTP error {described}; "
            "this is an error page, not the page that was asked for",
        )
    )


def test_failed_action_does_not_claim_a_match() -> None:
    page = observation(element("e1", value="lumen"))
    action = FillAction(agent_id="e1", text="lumen")
    failed = result(
        action,
        success=False,
        error={"kind": "element_disabled", "message": "disabled", "agent_id": "e1"},
    )

    verification = verify_action(action, failed, page, page)

    assert verification.action_succeeded is False
    assert verification.target is not None
    assert verification.target.value_matches is None


def test_wait_that_saw_its_text_reports_it_with_what_changed() -> None:
    before = observation(text="Searching the warehouse...")
    after = observation(element("e1", tag="a", role="link", name="Pico 12"), text="1 result")
    action = WaitAction(text="result", timeout_ms=5_000)
    outcome = WaitOutcome(timeout_ms=5_000, capped=False, waited_ms=1_180, condition_met=True)

    verification = verify_action(action, result(action, wait=outcome), before, after)

    assert verification.wait_condition_met is True
    assert verification.target is None
    assert verification.changes == (
        "Visible page text changed",
        "Element appeared: e1 link 'Pico 12'",
        "Waited 1180 ms until the page showed 'result'",
    )


def test_wait_that_timed_out_reports_no_change_it_did_not_see() -> None:
    page = observation(text="Searching the warehouse...")
    action = WaitAction(text="result", timeout_ms=300)
    outcome = WaitOutcome(timeout_ms=300, capped=False, waited_ms=304, condition_met=False)
    failure = ActionFailure(kind="wait_timed_out", message="Cannot wait: no text.")
    failed = result(action, success=False, error=failure, wait=outcome)

    verification = verify_action(action, failed, page, page)

    assert verification.action_succeeded is False
    assert verification.wait_condition_met is False
    assert verification.changes == ()


def test_wait_without_text_has_no_condition() -> None:
    before = observation(text="Searching the warehouse...")
    after = observation(text="1 result")
    action = WaitAction(timeout_ms=2_000)
    outcome = WaitOutcome(timeout_ms=2_000, capped=False, waited_ms=2_001, condition_met=None)

    verification = verify_action(action, result(action, wait=outcome), before, after)

    assert verification.wait_condition_met is None
    assert verification.changes == ("Visible page text changed",)
    assert verify_action(action, result(action, wait=outcome), after, after).changes == ()
