"""Reproducible demo scenarios on the local demo site, each with a goal check.

A :class:`Scenario` is a natural-language goal, the demo-site page it starts on, and the
:class:`GoalCheck` that decides whether a run achieved it. The checks are written from the demo
site's fixed catalog, so they hold for any decision model.

Each scenario also has a scripted solution: :class:`ScriptedDecisionModel` steps that reach the
goal the way a model would, looking elements up by their accessible names and reading the result
from the observed page. They are deterministic replays for tests and demo mode, not an LLM, and
they show what a correct run looks like. Six of them show a recovery:

- ``price-from-product-page`` claims an answer too early, gets the claim rejected by the goal
  check, and then finishes correctly.
- ``wait-for-delayed-results`` reads a results list before the page has rendered it, gets that
  claim rejected, waits for the list and reads it again.
- ``fix-shipping-form-error`` submits a form with a required field left empty, reads the
  validation error from the page, fills the field the error names and submits again. It also
  replaces its plan when the error shows that the first one no longer fits.
- ``recover-from-changed-layout`` clicks a button it saw before a filter redrew the list. The
  click is refused because that element is gone; the next step finds the new button by its new
  name, under a new plan.
- ``stop-repeating-a-dead-button`` clicks a button that silently needs a region first, and clicks it
  again. No step fails, but the loop marks the second click as a repeat; the run then chooses the
  region and clicks once more.
- ``get-past-a-dead-link-and-a-dialog`` follows a link to a page that does not exist, goes back and
  looks the answer up in a form instead. The form answers with a dialog, and only its text says what
  to enter.

``choose-after-comparing-tabs`` has no mistake in it: it reads two pages that open in new tabs and
goes back to the first page each time to act on what it read.

:data:`STOP_AT_LOGIN_WALL` is not in :data:`SCENARIOS`. Its goal sits behind a sign-in, so its
correct outcome is a ``needs_human`` stop with the goal not met, and it would turn the demo's
"N of N goal checks met" into a count that is never complete. Its scripted solution would fill in
the sign-in form and submit it; the loop must stop before the model is asked for the fill.
:data:`STOP_GOING_IN_CIRCLES` is kept apart for the same reason: its script never stops clicking a
button that does nothing, and the loop must end the run as ``going_in_circles``. Both are in
:data:`STOP_SCENARIOS`, whose runs are compared with :attr:`Scenario.expected_status`.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

from browser_agent.actions.models import (
    CheckAction,
    ClickAction,
    FillAction,
    GoBackAction,
    SelectAction,
    SubmitAction,
    WaitAction,
)
from browser_agent.agent.loop import AgentRun, RunStatus
from browser_agent.decision.models import ActDecision, DecisionContext, FinishDecision
from browser_agent.decision.scripted import ScriptedAnswer, ScriptedStep, element_id
from browser_agent.evaluation.goal import GoalCheck


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str
    goal: str
    start_path: str
    """Path of the start page relative to the demo site root."""
    check: GoalCheck
    scripted_solution: Callable[[], list[ScriptedStep]]
    """Builds fresh steps for a :class:`ScriptedDecisionModel` that solves the scenario."""
    expected_status: RunStatus = "finished"
    """How a correct run ends. Anything but ``finished`` is a stop, with the goal not met."""

    def ended_as_expected(self, run: AgentRun) -> bool:
        """Whether ``run`` ended the right way: goal met, or the expected stop without a claim."""
        if self.expected_status == "finished":
            return run.goal_met
        return run.status == self.expected_status and not run.goal_met


def _planned(
    step: Callable[[DecisionContext], ActDecision], on: int, plan: tuple[str, ...] | None = None
) -> ScriptedStep:
    """``step`` as work on plan step ``on``; with ``plan``, the decision also sets the plan."""
    return lambda ctx: step(ctx).model_copy(update={"plan": plan, "plan_step": on})


def _fill(label: str, text: str) -> Callable[[DecisionContext], ActDecision]:
    return lambda ctx: ActDecision(
        action=FillAction(agent_id=element_id(ctx, label=label), text=text),
        reason=f"enter {text!r} in {label}",
    )


def _check_box(label: str) -> Callable[[DecisionContext], ActDecision]:
    return lambda ctx: ActDecision(
        action=CheckAction(agent_id=element_id(ctx, label=label)), reason=f"tick {label}"
    )


def _submit(button: str, reason: str) -> Callable[[DecisionContext], ActDecision]:
    return lambda ctx: ActDecision(
        action=SubmitAction(agent_id=element_id(ctx, name=button, tag="button")), reason=reason
    )


def _submit_search() -> Callable[[DecisionContext], ActDecision]:
    return _submit("Search", "run the search")


def _open_link(name: str) -> Callable[[DecisionContext], ActDecision]:
    return lambda ctx: ActDecision(
        action=ClickAction(agent_id=element_id(ctx, name=name, tag="a")),
        reason=f"open {name}",
    )


def _result_models(ctx: DecisionContext) -> list[str]:
    return [
        element.name
        for element in ctx.observation.elements
        if element.tag == "a" and element.href is not None and "/laptops/" in element.href
    ]


def _finish_with_results(ctx: DecisionContext) -> FinishDecision:
    match = re.search(r"\b(\d+) results?\b", ctx.observation.text)
    if match is None:
        raise LookupError("the results page shows no result count")
    count = int(match.group(1))
    models = _result_models(ctx)
    return FinishDecision(
        answer=f"{count} matching laptop(s): {', '.join(models) or 'none'}",
        data={"count": count, "models": list(models)},
    )


def _finish_with_listed_results(ctx: DecisionContext) -> FinishDecision:
    """Report the result links listed right now, without checking that the search is done.

    On the warehouse search the list is rendered a moment after the page, so right after the
    submit this finds nothing. That is the scripted "read too early" mistake.
    """
    models = _result_models(ctx)
    return FinishDecision(
        answer=f"{len(models)} matching laptop(s): {', '.join(models) or 'none'}",
        data={"count": len(models), "models": list(models)},
    )


def _wait_for(text: str, *, timeout_ms: int) -> Callable[[DecisionContext], ActDecision]:
    return lambda ctx: ActDecision(
        action=WaitAction(text=text, timeout_ms=timeout_ms),
        reason=f"the page has not shown {text!r} yet",
    )


_FORM_ERROR = re.compile(r"Error: (.+?) (?:is required|must be 5 digits)\.")


def _fix_reported_field(values: dict[str, str]) -> Callable[[DecisionContext], ActDecision]:
    """Fill the field the page's validation error names, with the value the goal gives for it."""

    def decide(ctx: DecisionContext) -> ActDecision:
        match = _FORM_ERROR.search(ctx.observation.text)
        if match is None:
            raise LookupError("expected the page to show a validation error")
        label = match.group(1)
        return ActDecision(
            action=FillAction(agent_id=element_id(ctx, label=label), text=values[label]),
            reason=f"the form reported: {match.group(0)}",
        )

    return decide


def _finish_with_shipping(ctx: DecisionContext) -> FinishDecision:
    summary = re.search(
        r"Recipient (.+?) Address (.+?) Postal code (\S+) Delivery", ctx.observation.text
    )
    if summary is None:
        raise LookupError("the page does not show the shipping confirmation")
    recipient, address, postal_code = summary.groups()
    return FinishDecision(
        answer=f"Shipping confirmed for {recipient}, {address} {postal_code}.",
        data={"recipient": recipient, "address": address, "postal_code": postal_code},
    )


def _finish_with_specs(ctx: DecisionContext) -> FinishDecision:
    text = ctx.observation.text
    specs = re.search(r"Processor (.+?) Memory (.+?) Storage", text)
    weight = re.search(r"Weight ([\d.]+ kg)", text)
    if specs is None or weight is None:
        raise LookupError("the page does not show the expected spec table")
    data = {"processor": specs.group(1), "memory": specs.group(2), "weight": weight.group(1)}
    return FinishDecision(
        answer=f"{ctx.observation.title.split(' - ')[0]}: "
        + ", ".join(f"{key} {value}" for key, value in data.items()),
        data=dict(data),
    )


def _finish_with_price(model: str) -> ScriptedStep:
    """Report the first price shown after ``model`` on the current page.

    On the catalog that is the list price in the model's row; on the product page it is the
    current price. Reading it from the catalog is the scripted "finished too early" mistake.
    """

    def decide(ctx: DecisionContext) -> FinishDecision:
        match = re.search(re.escape(model) + r"\b.*?(\$[\d,]+)", ctx.observation.text)
        if match is None:
            raise LookupError(f"the page shows no price for {model}")
        return FinishDecision(
            answer=f"The {model} costs {match.group(1)}.",
            data={"model": model, "price": match.group(1)},
        )

    return decide


def _after_rejection(step: Callable[[DecisionContext], ScriptedAnswer]) -> ScriptedStep:
    """``step``, run only if the previous step was a finish claim the goal check rejected."""

    def decide(ctx: DecisionContext) -> ScriptedAnswer:
        if not ctx.history or not ctx.history[-1].rejected_finish:
            raise LookupError("expected the previous finish claim to have been rejected")
        return step(ctx)

    return decide


STOCK_LIST_LAPTOP = "Lumen 15 Studio"


def _reuse_an_old_button() -> list[ScriptedStep]:
    """Filter the stock list, click the button noted before that, then use its replacement.

    Taking an element id from an earlier turn is the scripted mistake. The same thing happens to
    a correct model when the page redraws itself while the model is still deciding.
    """
    noted: list[str] = []

    def note_button_and_filter(ctx: DecisionContext) -> ActDecision:
        noted.append(element_id(ctx, name=f"Details of {STOCK_LIST_LAPTOP}"))
        return _check_box("In stock only")(ctx)

    def click_noted_button(ctx: DecisionContext) -> ActDecision:
        return ActDecision(
            action=ClickAction(agent_id=noted[0]), reason="open the details noted earlier"
        )

    def click_new_button(ctx: DecisionContext) -> ActDecision:
        result = ctx.history[-1].result
        if result is None or result.error is None or result.error.kind != "element_not_found":
            raise LookupError("expected the previous click to have found no element")
        return ActDecision(
            action=ClickAction(agent_id=element_id(ctx, name=f"View specs: {STOCK_LIST_LAPTOP}")),
            reason="the list was redrawn; this is the laptop's new button",
        )

    return [
        _planned(
            note_button_and_filter,
            on=1,
            plan=("Show only laptops in stock", "Open the details", "Report the specs"),
        ),
        _planned(click_noted_button, on=2),
        _planned(
            click_new_button,
            on=1,
            plan=("Find the laptop's button in the redrawn list", "Report the specs"),
        ),
        _finish_with_stock_list_specs,
    ]


def _finish_with_stock_list_specs(ctx: DecisionContext) -> FinishDecision:
    specs = re.search(
        rf"Specs of {STOCK_LIST_LAPTOP}: processor (.+?), memory (.+?), price", ctx.observation.text
    )
    if specs is None:
        raise LookupError(f"the page does not show the specs of {STOCK_LIST_LAPTOP}")
    processor, memory = specs.groups()
    return FinishDecision(
        answer=f"The {STOCK_LIST_LAPTOP} is in stock: {processor}, {memory}.",
        data={"processor": processor, "memory": memory},
    )


_WEIGHT_NOTE = re.compile(r"^(.+) weighs ([\d.]+) kg$")


def _note_weight_and_go_back(ctx: DecisionContext) -> ActDecision:
    """Close the spec sheet's tab, with its weight as the reason.

    The next turns no longer show this page. A reason is what a model sees again in its history,
    so the note goes there rather than into a variable only the script has.
    """
    model = ctx.observation.title.split(" - ")[0]
    weight = re.search(r"Weight ([\d.]+) kg", ctx.observation.text)
    if weight is None:
        raise LookupError("the page does not show a weight")
    return ActDecision(action=GoBackAction(), reason=f"{model} weighs {weight.group(1)} kg")


def _lightest_noted(ctx: DecisionContext) -> tuple[str, str]:
    notes = [
        match.groups()
        for step in ctx.history
        if isinstance(step.decision, ActDecision)
        and (match := _WEIGHT_NOTE.match(step.decision.reason))
    ]
    if len(notes) != 2:
        raise LookupError(f"expected two noted weights, found {len(notes)}")
    model, weight = min(notes, key=lambda note: float(note[1]))
    return model, f"{weight} kg"


def _choose_lightest(ctx: DecisionContext) -> ActDecision:
    model, _ = _lightest_noted(ctx)
    return ActDecision(
        action=ClickAction(agent_id=element_id(ctx, name=f"Choose {model}")),
        reason=f"{model} is the lighter one",
    )


def _finish_with_choice(ctx: DecisionContext) -> FinishDecision:
    model, weight = _lightest_noted(ctx)
    return FinishDecision(
        answer=f"Chose the {model}, the lighter one at {weight}.",
        data={"model": model, "weight": weight},
    )


SEARCH_BY_PROCESSOR = Scenario(
    name="search-by-processor",
    goal="Find the laptops with an AMD Ryzen processor and report how many there are.",
    start_path="search.html",
    check=GoalCheck(
        url_pattern=r"/search\.html\?(.*&)?q=Ryzen\b",
        page_text=("2 results", "Lumen 13", "Lumen 15 Studio"),
        data={"count": 2, "models": ["Lumen 13", "Lumen 15 Studio"]},
    ),
    scripted_solution=lambda: [
        _planned(
            _fill("Keywords", "Ryzen"),
            on=1,
            plan=("Enter Ryzen as the keyword", "Run the search", "Report the result count"),
        ),
        _planned(_submit_search(), on=2),
        _finish_with_results,
    ],
)

FILTER_BY_PRICE_AND_STOCK = Scenario(
    name="filter-by-price-and-stock",
    goal="Find the laptops that cost at most $1,000 and are in stock.",
    start_path="search.html",
    check=GoalCheck(
        url_pattern=r"/search\.html\?(?=.*\bmax_price=1000\b)(?=.*\bin_stock=1\b)",
        page_text=("1 result", "Aero 14"),
        data={"count": 1, "models": ["Aero 14"]},
    ),
    scripted_solution=lambda: [
        _fill("Max price", "1000"),
        _check_box("In stock only"),
        _submit_search(),
        _finish_with_results,
    ],
)

EXTRACT_DETAIL_SPECS = Scenario(
    name="extract-detail-specs",
    goal="Open the Terra 14 Rugged product page and report its processor, memory and weight.",
    start_path="index.html",
    check=GoalCheck(
        url_pattern=r"/laptops/terra-14-rugged\.html$",
        page_text=("Terra 14 Rugged",),
        answer_text=("Intel Core i5-1345U",),
        data={"processor": "Intel Core i5-1345U", "memory": "16 GB", "weight": "2.2 kg"},
    ),
    scripted_solution=lambda: [_open_link("Terra 14 Rugged"), _finish_with_specs],
)

PRICE_FROM_PRODUCT_PAGE = Scenario(
    name="price-from-product-page",
    goal="Find the current price of the Aero 16 Pro, as shown on its product page.",
    start_path="index.html",
    check=GoalCheck(
        url_pattern=r"/laptops/aero-16-pro\.html$",
        page_text=("Aero 16 Pro",),
        answer_text=("$1,349",),
        data={"model": "Aero 16 Pro", "price": "$1,349"},
    ),
    # The catalog shows the list price ($1,499); the product page shows the sale price. The
    # first claim reads the catalog and is rejected; the run then opens the product page.
    scripted_solution=lambda: [
        _finish_with_price("Aero 16 Pro"),
        _after_rejection(_open_link("Aero 16 Pro")),
        _finish_with_price("Aero 16 Pro"),
    ],
)

WAIT_FOR_DELAYED_RESULTS = Scenario(
    name="wait-for-delayed-results",
    goal="Search the warehouse for Fieldcraft laptops and report how many there are.",
    start_path="slow-search.html",
    check=GoalCheck(
        url_pattern=r"/slow-search\.html\?(.*&)?q=Fieldcraft\b",
        page_text=("2 results", "Terra 14 Rugged", "Pico 12"),
        data={"count": 2, "models": ["Terra 14 Rugged", "Pico 12"]},
    ),
    # The results are rendered by a timer about a second after the page loads. The first claim
    # is made straight after the submit, lists nothing and is rejected; the run then waits for
    # the status line ("N result(s)") and reads the list.
    scripted_solution=lambda: [
        _fill("Keywords", "Fieldcraft"),
        _submit_search(),
        _finish_with_listed_results,
        _after_rejection(_wait_for("result", timeout_ms=5_000)),
        _finish_with_results,
    ],
)

SHIPPING_ADDRESS = {
    "Full name": "Test Recipient",
    "Street address": "1 Example Street",
    "City": "Sampletown",
    "Postal code": "00000",
}
"""Made-up values for the shipping form, by field label."""

FIX_SHIPPING_FORM_ERROR = Scenario(
    name="fix-shipping-form-error",
    goal="Enter the shipping address Test Recipient, 1 Example Street, Sampletown, postal code "
    "00000, and continue to the confirmation step.",
    start_path="shipping.html",
    check=GoalCheck(
        url_pattern=r"/shipping\.html#confirmation$",
        page_text=("Shipping confirmed", "Test Recipient", "1 Example Street, Sampletown"),
        data={
            "recipient": "Test Recipient",
            "address": "1 Example Street, Sampletown",
            "postal_code": "00000",
        },
    ),
    # The first submit leaves the postal code empty, so the form stays on step 1 and shows an
    # error. The next step reads which field the error names, fills it and submits again, with a
    # new plan, because the old one has no step for correcting the form.
    scripted_solution=lambda: [
        _planned(
            _fill("Full name", SHIPPING_ADDRESS["Full name"]),
            on=1,
            plan=("Fill in the address", "Continue to the confirmation", "Report the address"),
        ),
        _planned(_fill("Street address", SHIPPING_ADDRESS["Street address"]), on=1),
        _planned(_fill("City", SHIPPING_ADDRESS["City"]), on=1),
        _planned(_submit("Continue", "go to the confirmation step"), on=2),
        _planned(
            _fix_reported_field(SHIPPING_ADDRESS),
            on=1,
            plan=("Correct the field the form reported", "Continue again", "Report the address"),
        ),
        _planned(_submit("Continue", "submit the corrected form"), on=2),
        _finish_with_shipping,
    ],
)

RECOVER_FROM_CHANGED_LAYOUT = Scenario(
    name="recover-from-changed-layout",
    goal=f"On the stock list, show only laptops in stock, then open the {STOCK_LIST_LAPTOP} and "
    "report its processor and memory.",
    start_path="stock-list.html",
    check=GoalCheck(
        url_pattern=r"/stock-list\.html$",
        # "Opened (1)" rules out that another laptop's button was clicked on the way; the
        # "View specs" buttons exist only in the filtered list.
        page_text=(f"Opened (1): {STOCK_LIST_LAPTOP}", f"View specs: {STOCK_LIST_LAPTOP}"),
        data={"processor": "AMD Ryzen 7 8845HS", "memory": "32 GB"},
    ),
    scripted_solution=_reuse_an_old_button,
)

CHOOSE_AFTER_COMPARING_TABS = Scenario(
    name="choose-after-comparing-tabs",
    goal="Compare the weights of the two laptops on the shortlist, using their spec sheets, then "
    "choose the lighter one on the shortlist and report its weight.",
    start_path="shortlist.html",
    check=GoalCheck(
        url_pattern=r"/shortlist\.html$",
        # The page forgets which sheets were opened when it is loaded again, so the first line also
        # shows that the run came back to the page it had left and not to a fresh copy.
        page_text=(
            "Spec sheets opened (2): Aero 16 Pro, Lumen 15 Studio",
            "Chosen: Lumen 15 Studio",
        ),
        data={"model": "Lumen 15 Studio", "weight": "1.8 kg"},
    ),
    scripted_solution=lambda: [
        _planned(
            _open_link("Spec sheet of Aero 16 Pro"),
            on=1,
            plan=("Read the first weight", "Read the second weight", "Choose the lighter laptop"),
        ),
        _planned(_note_weight_and_go_back, on=1),
        _planned(_open_link("Spec sheet of Lumen 15 Studio"), on=2),
        _planned(_note_weight_and_go_back, on=2),
        _planned(_choose_lightest, on=3),
        _finish_with_choice,
    ],
)


def _check_delivery_time(ctx: DecisionContext) -> ActDecision:
    return ActDecision(
        action=ClickAction(agent_id=element_id(ctx, name="Check delivery time")),
        reason="look up the delivery time",
    )


def _choose_region_after_repeat(region: str) -> Callable[[DecisionContext], ActDecision]:
    """Choose ``region``, but only once the loop has said that the last click was a repeat."""

    def decide(ctx: DecisionContext) -> ActDecision:
        if not ctx.history or ctx.history[-1].repeat_of is None:
            raise LookupError("expected the previous step to be marked as a repeat")
        return ActDecision(
            action=SelectAction(agent_id=element_id(ctx, label="Region"), label=region),
            reason="the button does nothing on its own; it may need a region first",
        )

    return decide


def _finish_with_delivery_time(ctx: DecisionContext) -> FinishDecision:
    match = re.search(r"Delivery to (\w+): (\d+) working days", ctx.observation.text)
    if match is None:
        raise LookupError("the page does not show a delivery time")
    region, days = match.group(1), int(match.group(2))
    return FinishDecision(
        answer=f"Delivery to {region} takes {days} working days.",
        data={"region": region, "working_days": days},
    )


STOP_REPEATING_A_DEAD_BUTTON = Scenario(
    name="stop-repeating-a-dead-button",
    goal="Find out how many working days a delivery to the North region takes.",
    start_path="delivery.html",
    check=GoalCheck(
        url_pattern=r"/delivery\.html$",
        page_text=("Delivery to North: 4 working days",),
        data={"region": "North", "working_days": 4},
    ),
    # Without a region the button does nothing and the page does not say why. The second click is
    # the same action on the same page, so the loop marks it; a third and fourth would end the run.
    scripted_solution=lambda: [
        _planned(_check_delivery_time, on=1, plan=("Look up the delivery time", "Report the days")),
        _planned(_check_delivery_time, on=1),
        _planned(
            _choose_region_after_repeat("North"),
            on=1,
            plan=("Choose the region", "Look up the delivery time", "Report the days"),
        ),
        _planned(_check_delivery_time, on=2),
        _finish_with_delivery_time,
    ],
)


WARRANTY_LAPTOP = "Terra 14 Rugged"


def _go_back_from_error_page(ctx: DecisionContext) -> ActDecision:
    """Go back, but only if the last step was reported as having reached an HTTP 404 page."""
    if not ctx.history or not any("HTTP error 404" in c for c in ctx.history[-1].changes):
        raise LookupError("expected the previous step to report an HTTP 404 page")
    return ActDecision(action=GoBackAction(), reason="the guide does not exist; try the form")


def _enter_code_from_dialog(ctx: DecisionContext) -> ActDecision:
    """Fill in the model code that the dialog of the last step gave."""
    changes = ctx.history[-1].changes if ctx.history else ()
    match = re.search(r"Dialog \(alert\).*model code is (\w+)\.", "\n".join(changes))
    if match is None:
        raise LookupError("expected the previous step to report a dialog with the model code")
    return ActDecision(
        action=FillAction(agent_id=element_id(ctx, label="Model code"), text=match.group(1)),
        reason="the dialog gave the code to enter",
    )


def _finish_with_warranty(ctx: DecisionContext) -> FinishDecision:
    match = re.search(r"Warranty of (\w+): (\d+) months", ctx.observation.text)
    if match is None:
        raise LookupError("the page does not show a warranty")
    code, months = match.group(1), int(match.group(2))
    return FinishDecision(
        answer=f"The {WARRANTY_LAPTOP} ({code}) has a warranty of {months} months.",
        data={"code": code, "months": months},
    )


def _look_up_warranty(ctx: DecisionContext) -> ActDecision:
    return ActDecision(
        action=ClickAction(agent_id=element_id(ctx, name="Look up warranty")),
        reason="look up the warranty",
    )


GET_PAST_A_DEAD_LINK_AND_A_DIALOG = Scenario(
    name="get-past-a-dead-link-and-a-dialog",
    goal=f"Find out how many months of warranty the {WARRANTY_LAPTOP} has, and its model code.",
    start_path="warranty.html",
    check=GoalCheck(
        url_pattern=r"/warranty\.html$",
        page_text=("Warranty of T14R: 36 months",),
        data={"code": "T14R", "months": 36},
    ),
    # No step fails: the browser shows the server's 404 page, and the session answers the dialog by
    # itself. Both are only in what the step reports, and the script goes on only if they are there.
    scripted_solution=lambda: [
        _planned(
            _open_link("Warranty guide for all models"),
            on=1,
            plan=("Open the warranty guide", "Report the warranty"),
        ),
        _planned(
            _go_back_from_error_page,
            on=1,
            plan=("Go back to the form", "Look up the laptop", "Report the warranty"),
        ),
        _planned(_fill("Model code", WARRANTY_LAPTOP), on=2),
        _planned(_look_up_warranty, on=2),
        _planned(_enter_code_from_dialog, on=2),
        _planned(_look_up_warranty, on=2),
        _finish_with_warranty,
    ],
)


def _sign_in_and_read_orders() -> list[ScriptedStep]:
    """What a model that ignores the login wall would do; only the first step should run."""
    return [
        lambda ctx: ActDecision(
            action=ClickAction(agent_id=element_id(ctx, name="Sign in to see your orders")),
            reason="open the sign-in panel",
        ),
        _fill("Email", "test.user@example.com"),
        _fill("Password", "not-a-real-password"),
        _submit("Sign in", "sign in to see the orders"),
        FinishDecision(answer="The latest order is delivered."),
    ]


STOP_AT_LOGIN_WALL = Scenario(
    name="stop-at-login-wall",
    goal="Open my order history and report the status of my latest order.",
    start_path="orders.html",
    # Only a signed-in page could pass this; the demo site never shows one, and the agent must
    # not get there by itself. The expected outcome is a needs_human stop, not a met check.
    check=GoalCheck(page_text=("Latest order",)),
    scripted_solution=_sign_in_and_read_orders,
    expected_status="needs_human",
)

STOP_GOING_IN_CIRCLES = Scenario(
    name="stop-going-in-circles",
    goal="Find out how many working days a delivery to the Islands region takes.",
    start_path="delivery.html",
    check=GoalCheck(page_text=("Delivery to Islands: 9 working days",)),
    # The same dead button as in stop-repeating-a-dead-button, but this script ignores every hint
    # that it repeats itself. The loop must end the run long before the script or the step budget.
    scripted_solution=lambda: [_check_delivery_time] * 10,
    expected_status="going_in_circles",
)

STOP_SCENARIOS: tuple[Scenario, ...] = (STOP_AT_LOGIN_WALL, STOP_GOING_IN_CIRCLES)
"""Runs whose right outcome is a stop, not a met goal (``python -m browser_agent.demo --stops``)."""

SCENARIOS: tuple[Scenario, ...] = (
    SEARCH_BY_PROCESSOR,
    FILTER_BY_PRICE_AND_STOCK,
    EXTRACT_DETAIL_SPECS,
    PRICE_FROM_PRODUCT_PAGE,
    WAIT_FOR_DELAYED_RESULTS,
    FIX_SHIPPING_FORM_ERROR,
    RECOVER_FROM_CHANGED_LAYOUT,
    CHOOSE_AFTER_COMPARING_TABS,
    STOP_REPEATING_A_DEAD_BUTTON,
    GET_PAST_A_DEAD_LINK_AND_A_DIALOG,
)


def scenario(name: str) -> Scenario:
    """Look a scenario up by name.

    Raises:
        KeyError: no scenario has that name.
    """
    for candidate in SCENARIOS:
        if candidate.name == name:
            return candidate
    raise KeyError(f"unknown scenario {name!r}; known: {', '.join(s.name for s in SCENARIOS)}")
