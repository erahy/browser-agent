"""Notice when a run goes in circles: an action done again on a page that looks the same as before.

A step repeats an earlier one when it performs the same action on the same visible state: URL,
title, text and listed elements with their values. Comparing states rather than consecutive actions
covers a button that does nothing and a walk back and forth between two pages with one rule. The
random document id is left out, so a page that was loaded again still counts as the same page.

Some steps are neither a repeat nor progress and leave the count alone: failed steps (the loop
counts those itself), waits (repeating one is how a slow page is handled) and scrolls that moved the
page (its scroll position is not part of an observation).
"""

import hashlib

from browser_agent.actions.models import Action, ActionResult, WaitAction
from browser_agent.observation.models import PageObservation


class RepeatTracker:
    """Remembers what was done on which page state during one run."""

    def __init__(self) -> None:
        self._first_done: dict[str, int] = {}
        self.in_a_row = 0
        """Repeated steps since the last step that did something new."""

    def note(
        self, index: int, action: Action, before: PageObservation, result: ActionResult
    ) -> int | None:
        """Record step ``index``; the earlier step it repeats, or ``None``."""
        scrolled = result.scroll is not None and result.scroll.moved
        if not result.success or scrolled or isinstance(action, WaitAction):
            return None
        first = self._first_done.setdefault(_fingerprint(action, before), index)
        if first == index:
            self.in_a_row = 0
            return None
        self.in_a_row += 1
        return first

    def reset(self) -> None:
        """Forget everything, for when someone else changed the page or the session."""
        self._first_done.clear()
        self.in_a_row = 0


def _fingerprint(action: Action, page: PageObservation) -> str:
    """A digest, so typed text and page content are not kept for the length of the run."""
    state = page.model_dump_json(exclude={"document_id"})
    return hashlib.sha256(f"{action.model_dump_json()}\n{state}".encode()).hexdigest()
