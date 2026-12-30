"""Plain-text rendering of a :class:`DecisionContext` for language-model providers.

The rendering is compact (one line per element) and deterministic, so prompts can be compared in
tests and token use stays predictable. Masked values are never shown, only marked as masked.

A plan the model sent earlier is shown back to it, with the step it said it is on.

When the goal check rejected a ``finish`` claim, the context gets a section saying so, with the
feedback of each unmet criterion: what went wrong, never the expected value.

When the last step only repeated an earlier one, the context says so and asks for something else.

When a person dealt with a sign-in or a CAPTCHA, the steps say so at the point where it happened.

An HTTP error or a dialog met while the start page opened stands before the first step. It stays
there when earlier steps are omitted, because nothing else in the context repeats it.
"""

import json

from browser_agent.decision.models import (
    ActDecision,
    DecisionContext,
    FinishDecision,
    HumanHandoff,
    StepRecord,
)
from browser_agent.decision.plan import Plan
from browser_agent.observation.models import InteractiveElement, PageObservation

SYSTEM_PROMPT = """\
You control a web browser to achieve the user's goal. Each turn you get the goal, the steps \
taken so far and the current page: its URL, title, visible text and interactive elements. Each \
element has an id such as e7; ids are valid only for the page they were listed on.

Answer with exactly one JSON decision:
- {"kind": "act", "action": {...}, "reason": "..."} to perform one action;
- {"kind": "finish", "answer": "...", "data": {...}} when the goal is achieved;
- {"kind": "ask_human", "reason": "..."} when you need a human: a login, a CAPTCHA, payment \
or personal details, or information only the user has.

With your first action also send "plan", a list of a few short steps toward the goal, and with \
every action "plan_step", the number of the step it works on. You will see the plan again each \
turn. Leave "plan" out after that, unless what you found means the plan has to change; then send \
the new one.

Never try to get past a CAPTCHA, a login or another access control yourself. Check the result \
of each action in the next observation before you rely on it. If the page is still loading \
content you need, use the wait action, with the text you expect to appear, instead of answering \
early; waiting does not get you past a CAPTCHA or a login.
"""

DEFAULT_HISTORY_STEPS = 10
DEFAULT_TEXT_CHARS = 3_000


def render_element(element: InteractiveElement) -> str:
    parts = [f"[{element.agent_id}]", element.tag]
    if element.input_type and element.input_type != element.tag:
        parts.append(f"type={element.input_type}")
    if element.role and element.role != element.tag:
        parts.append(f"role={element.role}")
    if element.name:
        parts.append(json.dumps(element.name))
    if element.label and element.label != element.name:
        parts.append(f"label={json.dumps(element.label)}")
    if element.placeholder:
        parts.append(f"placeholder={json.dumps(element.placeholder)}")
    if element.href:
        parts.append(f"href={element.href}")
    if element.value_masked:
        parts.append("value=(masked)")
    elif element.value:
        parts.append(f"value={json.dumps(element.value)}")
    if element.checked is not None:
        parts.append("checked" if element.checked else "unchecked")
    if not element.enabled:
        parts.append("disabled")
    if not element.in_viewport:
        parts.append("(off-screen)")
    return " ".join(parts)


def render_observation(
    observation: PageObservation, *, max_text_chars: int = DEFAULT_TEXT_CHARS
) -> str:
    lines = [f"URL: {observation.url}", f"Title: {observation.title}"]
    signals = observation.signals
    if signals.likely_captcha:
        lines.append("Warning: this page appears to contain a CAPTCHA.")
    if signals.likely_login_wall:
        lines.append("Note: this page has a password field (login or account form).")

    text = observation.text
    truncated = observation.text_truncated or len(text) > max_text_chars
    lines += ["", "Page text:", text[:max_text_chars] + (" [...]" if truncated else "")]

    lines += ["", "Interactive elements:"]
    lines += [render_element(element) for element in observation.elements] or ["(none)"]
    if observation.elements_truncated:
        hidden = observation.interactive_visible - len(observation.elements)
        lines.append(f"(and {hidden} more not listed; scroll to see them)")
    return "\n".join(lines)


def render_step(step: StepRecord) -> str:
    decision = step.decision
    if decision is None:
        head = "invalid answer"
    elif isinstance(decision, ActDecision):
        action = decision.action.model_dump(mode="json", exclude_none=True)
        head = f"{json.dumps(action, sort_keys=True)} ({decision.reason})"
    elif isinstance(decision, FinishDecision):
        claim = {"answer": decision.answer, "data": decision.data}
        head = f"finish {json.dumps(claim, sort_keys=True)}"
    else:
        head = decision.kind
    lines = [f"{step.index}. {head}"]
    if step.error is not None:
        lines.append(f"   failed: {step.error}")
    lines += [f"   - {change}" for change in step.changes]
    if step.result is not None and not step.changes and step.error is None:
        lines.append("   - nothing visible changed")
    if step.repeat_of is not None:
        lines.append(f"   - same action on the same page as step {step.repeat_of}")
    return "\n".join(lines)


def render_handoff(handoff: HumanHandoff) -> str:
    """Tells the model that a person took over, so it neither repeats that part nor claims it."""
    return (
        f"(A person took over here: {handoff.reason}. The page no longer needs them and the run "
        "went on. Continue from the current page; do not try to do that part again or say that "
        "you did it.)"
    )


def render_history(context: DecisionContext, *, history_steps: int) -> list[str]:
    """The start page's notes, then the latest steps with every completed hand-off in its place.

    Hand-offs of omitted steps are kept too.
    """
    omitted = max(0, len(context.history) - max(0, history_steps))
    resumed = [handoff for handoff in context.handoffs if handoff.outcome == "resumed"]
    lines = [f"- {note}" for note in context.start_notes]
    if lines:
        lines.insert(0, "When the start page opened:")
    if omitted:
        lines.append(f"({omitted} earlier step(s) omitted)")
    lines += [render_handoff(handoff) for handoff in resumed if handoff.after_step <= omitted]
    for position, step in enumerate(context.history[omitted:], start=omitted + 1):
        lines.append(render_step(step))
        lines += [render_handoff(h) for h in resumed if h.after_step == position]
    return lines or ["(none)"]


def render_rejection(step: StepRecord) -> str:
    """Why the goal check rejected the finish claim of ``step``, without the expected values."""
    lines = [f"Your finish claim at step {step.index} was rejected: the goal is not met yet."]
    if step.goal_check is not None:
        problems = [c.feedback for c in step.goal_check.criteria if c.status != "passed"]
        # Several criteria of one kind can give the same sentence; say it once.
        lines += [f"- {problem}" for problem in dict.fromkeys(problems) if problem]
    lines.append(
        "Keep working on the goal and finish again once the current page shows the result."
    )
    return "\n".join(lines)


def render_repeat(step: StepRecord) -> str:
    """Tells the model that its last step got it nowhere new."""
    return (
        f"You are going in circles: step {step.index} did the same thing on the same page as step "
        f"{step.repeat_of}. Doing it again will not help, and the run is stopped if this goes on. "
        "Try a different action, finish if you already have what the goal asks for, or ask a "
        "human."
    )


def render_plan(plan: Plan, *, last_step_failed: bool = False) -> str:
    """The plan with the current step marked, and a nudge to rethink it after a failed step."""
    origin = "made" if plan.revision == 1 else "revised"
    lines = [f"Your plan ({origin} at step {plan.set_at_step}; > marks the step you are on):"]
    for number, step in enumerate(plan.steps, start=1):
        lines.append(f"{'>' if number == plan.current else ' '} {number}. {step}")
    if last_step_failed:
        lines.append("The last step failed. If the plan no longer fits, send a new one.")
    return "\n".join(lines)


def render_context(context: DecisionContext, *, history_steps: int = DEFAULT_HISTORY_STEPS) -> str:
    """The user message for one decision: goal, plan, recent steps, a rejected claim, the page."""
    rejected = context.rejected_finish
    last = context.history[-1] if context.history else None
    repeated = last if last is not None and last.repeat_of is not None else None
    plan: list[str] = []
    if context.plan is not None:
        failed = last is not None and last.failed
        plan = ["", render_plan(context.plan, last_step_failed=failed)]
    return "\n".join(
        [
            f"Goal: {context.goal}",
            f"Step {context.step} of at most {context.max_steps}.",
            *plan,
            "",
            "Steps so far:",
            *render_history(context, history_steps=history_steps),
            *([] if rejected is None else ["", render_rejection(rejected)]),
            *([] if repeated is None else ["", render_repeat(repeated)]),
            "",
            "Current page:",
            render_observation(context.observation),
        ]
    )
