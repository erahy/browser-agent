"""Compare the observations taken before and after an action. Facts only, no goal judgement."""

from collections.abc import Iterable
from http import HTTPStatus

from browser_agent.actions.models import (
    Action,
    ActionResult,
    ActionVerification,
    CheckAction,
    FillAction,
    SelectAction,
    TargetVerification,
    UncheckAction,
    WaitAction,
)
from browser_agent.browser.events import BrowserEvent, DialogEvent
from browser_agent.observation.models import InteractiveElement, PageObservation

# observe.js collapses whitespace and cuts values at this many characters.
_OBSERVED_VALUE_LIMIT = 500
# A page writes its dialogs, so their length is not under our control.
_DIALOG_TEXT_LIMIT = 300


def verify_action(
    action: Action, result: ActionResult, before: PageObservation, after: PageObservation
) -> ActionVerification:
    """Describe what differs between ``before`` and ``after`` for an executed ``action``."""
    new_document = before.document_id != after.document_id
    changes: list[str] = []

    if result.tab == "opened":
        changes.append("Opened in a new tab, now the current page; go_back returns from it")
    elif result.tab == "closed":
        changes.append("The tab was closed; back on the page it was opened from")
    if new_document and result.tab != "closed":
        changes.append("A new document was loaded (element ids restarted)")
    if result.http_status is not None and result.http_status >= 400:
        changes.append(describe_error_page(result.http_status))
    if before.url != after.url:
        changes.append(f"URL changed from {before.url} to {after.url}")
    if before.title != after.title:
        changes.append(f"Title changed from {before.title!r} to {after.title!r}")
    text_changed = before.text != after.text
    if text_changed and not new_document:
        changes.append("Visible page text changed")

    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    values: tuple[str, ...] = ()
    checked: tuple[str, ...] = ()
    enabled: tuple[str, ...] = ()
    target: TargetVerification | None = None
    if not new_document:
        old = {el.agent_id: el for el in before.elements}
        new = {el.agent_id: el for el in after.elements}
        both = [agent_id for agent_id in new if agent_id in old]
        added = tuple(agent_id for agent_id in new if agent_id not in old)
        removed = tuple(agent_id for agent_id in old if agent_id not in new)
        values = tuple(i for i in both if old[i].value != new[i].value)
        checked = tuple(i for i in both if old[i].checked != new[i].checked)
        enabled = tuple(i for i in both if old[i].enabled != new[i].enabled)
        for agent_id in added:
            changes.append(f"Element appeared: {_label(new[agent_id])}")
        for agent_id in removed:
            changes.append(f"Element disappeared or was hidden: {_label(old[agent_id])}")
        for agent_id in values:
            if new[agent_id].value_masked:
                changes.append(f"Value changed (masked): {_label(new[agent_id])}")
            else:
                changes.append(
                    f"Value of {_label(new[agent_id])} changed from {old[agent_id].value!r} "
                    f"to {new[agent_id].value!r}"
                )
        for agent_id in checked:
            state = "checked" if new[agent_id].checked else "unchecked"
            changes.append(f"Now {state}: {_label(new[agent_id])}")
        for agent_id in enabled:
            state = "enabled" if new[agent_id].enabled else "disabled"
            changes.append(f"Now {state}: {_label(new[agent_id])}")
        if action.target_id is not None:
            target = _verify_target(action, result, old.get(action.target_id), new)

    scrolled: bool | None = None
    if result.scroll is not None:
        scrolled = result.scroll.moved
        if scrolled:
            before_pos, after_pos = result.scroll.before, result.scroll.after
            changes.append(
                f"Scrolled from ({before_pos.x}, {before_pos.y}) to ({after_pos.x}, {after_pos.y})"
            )
    wait_condition_met: bool | None = None
    if isinstance(action, WaitAction) and result.wait is not None:
        wait_condition_met = result.wait.condition_met
        if wait_condition_met:
            changes.append(
                f"Waited {result.wait.waited_ms} ms until the page showed {action.text!r}"
            )
    changes += describe_events((*result.dialogs, *result.page_errors))

    return ActionVerification(
        action_succeeded=result.success,
        new_document=new_document,
        url_changed=before.url != after.url,
        title_changed=before.title != after.title,
        text_changed=text_changed,
        elements_added=added,
        elements_removed=removed,
        values_changed=values,
        checked_changed=checked,
        enabled_changed=enabled,
        target=target,
        scrolled=scrolled,
        wait_condition_met=wait_condition_met,
        new_dialogs=len(result.dialogs),
        new_page_errors=len(result.page_errors),
        changes=tuple(changes),
    )


def describe_error_page(status: int) -> str:
    """The line that tells the model a loaded document is an HTTP error page."""
    return (
        f"The server answered with HTTP error {describe_status(status)}; "
        "this is an error page, not the page that was asked for"
    )


def describe_events(events: Iterable[BrowserEvent]) -> list[str]:
    """One line per dialog or page error, with the text of a dialog quoted and cut."""
    return [
        f"Dialog ({event.dialog_type}) opened and was {event.response}; "
        + _describe_dialog_text(event.message)
        if isinstance(event, DialogEvent)
        else f"Page error: {event.message}"
        for event in events
    ]


def describe_status(status: int) -> str:
    try:
        return f"{status} ({HTTPStatus(status).phrase})"
    except ValueError:
        return str(status)


def _describe_dialog_text(message: str) -> str:
    text = " ".join(message.split())
    if not text:
        return "it had no text"
    if len(text) > _DIALOG_TEXT_LIMIT:
        text = text[:_DIALOG_TEXT_LIMIT] + " [...]"
    return f"it said {text!r}"


def _verify_target(
    action: Action,
    result: ActionResult,
    old: InteractiveElement | None,
    new: dict[str, InteractiveElement],
) -> TargetVerification:
    agent_id = action.target_id
    assert agent_id is not None
    current = new.get(agent_id)
    masked = (old is not None and old.value_masked) or (
        current is not None and current.value_masked
    )

    expected_value: str | None = None
    if isinstance(action, FillAction):
        expected_value = _as_observed(action.text)
    elif isinstance(action, SelectAction) and result.selected_option is not None:
        expected_value = _as_observed(result.selected_option.label)
    value_matches: bool | None = None
    if result.success and expected_value is not None and current is not None and not masked:
        value_matches = current.value == expected_value

    expected_checked: bool | None = None
    if isinstance(action, CheckAction):
        expected_checked = True
    elif isinstance(action, UncheckAction):
        expected_checked = False
    checked_matches: bool | None = None
    if result.success and expected_checked is not None and current is not None:
        checked_matches = current.checked == expected_checked

    return TargetVerification(
        agent_id=agent_id,
        present_before=old is not None,
        present_after=current is not None,
        value_before=old.value if old is not None else None,
        value_after=current.value if current is not None else None,
        value_masked=masked,
        checked_before=old.checked if old is not None else None,
        checked_after=current.checked if current is not None else None,
        expected_value=None if masked else expected_value,
        value_matches=value_matches,
        expected_checked=expected_checked,
        checked_matches=checked_matches,
    )


def _as_observed(text: str) -> str:
    return " ".join(text.split())[:_OBSERVED_VALUE_LIMIT]


def _label(element: InteractiveElement) -> str:
    kind = element.role or element.tag
    name = f" {element.name!r}" if element.name else ""
    return f"{element.agent_id} {kind}{name}"
