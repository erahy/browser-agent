"""Reproducible demo scenarios on the local demo site, each with a goal check.

A :class:`Scenario` is a natural-language goal, the demo-site page it starts on, and the
:class:`GoalCheck` that decides whether a run achieved it. The checks are written from the demo
site's fixed catalog, so they hold for any decision model.

Each scenario also has a scripted solution: :class:`ScriptedDecisionModel` steps that reach the
goal the way a model would, looking elements up by their accessible names and reading the result
from the observed page. They are deterministic replays for tests and demo mode, not an LLM, and
they show what a correct run looks like. One of them, ``price-from-product-page``, shows a
recovery: it first claims an answer too early, gets the claim rejected by the goal check, and
then finishes correctly.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

from browser_agent.actions.models import CheckAction, ClickAction, FillAction, SubmitAction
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


def _fill(label: str, text: str) -> ScriptedStep:
    return lambda ctx: ActDecision(
        action=FillAction(agent_id=element_id(ctx, label=label), text=text),
        reason=f"enter {text!r} in {label}",
    )


def _check_box(label: str) -> ScriptedStep:
    return lambda ctx: ActDecision(
        action=CheckAction(agent_id=element_id(ctx, label=label)), reason=f"tick {label}"
    )


def _submit_search() -> ScriptedStep:
    return lambda ctx: ActDecision(
        action=SubmitAction(agent_id=element_id(ctx, name="Search", tag="button")),
        reason="run the search",
    )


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


SEARCH_BY_PROCESSOR = Scenario(
    name="search-by-processor",
    goal="Find the laptops with an AMD Ryzen processor and report how many there are.",
    start_path="search.html",
    check=GoalCheck(
        url_pattern=r"/search\.html\?(.*&)?q=Ryzen\b",
        page_text=("2 results", "Lumen 13", "Lumen 15 Studio"),
        data={"count": 2, "models": ["Lumen 13", "Lumen 15 Studio"]},
    ),
    scripted_solution=lambda: [_fill("Keywords", "Ryzen"), _submit_search(), _finish_with_results],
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

SCENARIOS: tuple[Scenario, ...] = (
    SEARCH_BY_PROCESSOR,
    FILTER_BY_PRICE_AND_STOCK,
    EXTRACT_DETAIL_SPECS,
    PRICE_FROM_PRODUCT_PAGE,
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
