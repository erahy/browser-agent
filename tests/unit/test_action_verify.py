from typing import Any

from browser_agent.actions import (
    ActionResult,
    CheckAction,
    ClickAction,
    FillAction,
    verify_action,
)
from browser_agent.actions.models import Action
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
    assert "Dialog (alert) opened and was dismissed" in verification.changes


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
