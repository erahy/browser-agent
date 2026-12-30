"""A run trace as one HTML file: ``report.html`` next to ``run.json``.

The report needs nothing but itself: screenshots are embedded, there is no script, and a
content security policy forbids every request. A trace holds text written by web pages and by a
model, so all of it is escaped and URLs are shown as text, not as links.
"""

import base64
import json
from html import escape
from pathlib import Path

from pydantic import JsonValue

from browser_agent.actions.models import ActionResult
from browser_agent.decision.models import ActDecision, FinishDecision, HumanHandoff
from browser_agent.evaluation.goal import GoalVerdict
from browser_agent.tracing.writer import RUN_FILE, RunTrace, TracedStep

REPORT_FILE = "report.html"

_POLICY = "default-src 'none'; img-src data:; style-src 'unsafe-inline'"

_STYLE = """
body { font: 15px/1.5 system-ui, sans-serif; color: #1b1b1b; background: #fff;
  max-width: 60rem; margin: 2rem auto; padding: 0 1rem; }
h1 { font-size: 1.4rem; } h2 { font-size: 1.15rem; margin-top: 2rem; }
h3 { font-size: 1rem; margin: 0 0 .5rem; }
dl { display: grid; grid-template-columns: max-content 1fr; gap: .25rem 1rem; margin: 0; }
dt { color: #555; } dd { margin: 0; }
dd, li, p, pre { overflow-wrap: anywhere; } pre { white-space: pre-wrap; margin: 0; }
section { border: 1px solid #ccc; border-left-width: 5px; padding: .8rem 1rem; margin: 1rem 0; }
section.failed { border-left-color: #b3261e; } section.handoff { border-left-color: #8a6100; }
.error { color: #b3261e; } .note { color: #555; }
img { display: block; max-width: 100%; border: 1px solid #ccc; margin-top: .8rem; }
"""


def write_report(folder: Path) -> Path:
    """Write ``report.html`` for the trace in ``folder``, replacing an earlier one.

    Raises:
        OSError: ``run.json`` cannot be read or the report cannot be written.
        pydantic.ValidationError: ``run.json`` is not a run trace.
    """
    trace = RunTrace.model_validate_json((folder / RUN_FILE).read_bytes())
    path = folder / REPORT_FILE
    path.write_text(render_report(trace, folder), encoding="utf-8")
    return path


def render_report(trace: RunTrace, folder: Path) -> str:
    """The report of ``trace``, with the screenshots it names in ``folder``."""
    body = [
        _tag("h1", trace.goal),
        _overview(trace),
        *(_tag("p", f"Warning: {warning}", "error") for warning in trace.warnings),
    ]
    if trace.verdict is not None:
        body += [_tag("h2", "Goal check"), _verdict(trace.verdict)]
    elif trace.status == "finished":
        body.append(
            _tag("p", "Not verified: this is the model's claim; no goal check was given.", "note")
        )
    if trace.plan is not None:
        steps = "".join(_tag("li", step) for step in trace.plan.steps)
        body += [
            _tag("h2", "Plan"),
            _tag(
                "p",
                f"Written by the model, revision {trace.plan.revision} (set at step "
                f"{trace.plan.set_at_step}); it last said it was on {trace.plan.current}.",
                "note",
            ),
            f"<ol>{steps}</ol>",
        ]
    if trace.start_notes:
        notes = "".join(_tag("li", note) for note in trace.start_notes)
        body += [_tag("h2", "Opening the start page"), f"<ul>{notes}</ul>"]
    body.append(_tag("h2", "Steps"))
    if not trace.steps:
        body.append(_tag("p", "No step was recorded.", "note"))
    body += [_handoff(handoff) for handoff in trace.handoffs if handoff.after_step == 0]
    for step in trace.steps:
        body.append(_step(step, folder))
        body += [_handoff(h) for h in trace.handoffs if h.after_step == step.index]
    body += [
        _tag("h2", "Final page"),
        _screenshot(folder, trace.final_screenshot, trace.final_screenshot_error, "Final page"),
    ]
    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{_POLICY}">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"{_tag('title', f'Run: {trace.goal}')}\n<style>{_STYLE}</style>\n</head>\n<body>\n"
        + "\n".join(body)
        + "\n</body>\n</html>\n"
    )


def _overview(trace: RunTrace) -> str:
    return _facts(
        [
            ("Status", trace.status),
            ("Reason", trace.reason),
            ("Answer", trace.answer),
            ("Data", _json(trace.data) if trace.data else None),
            ("Model", trace.model),
            ("Started", f"{trace.started_at:%Y-%m-%d %H:%M:%S %Z}"),
            ("Duration", _seconds(trace.duration_ms)),
            ("Start page", trace.start_url),
            ("Final page", trace.final_url),
        ]
    )


def _step(step: TracedStep, folder: Path) -> str:
    decision = step.decision
    facts: list[tuple[str, str | None]] = []
    if decision is None:
        what = "invalid answer"
    elif isinstance(decision, ActDecision):
        what = decision.action.kind
        arguments = decision.action.model_dump(mode="json", exclude={"kind"}, exclude_none=True)
        facts += [
            ("Why", decision.reason),
            ("Arguments", _json(arguments) if arguments else None),
        ]
    elif isinstance(decision, FinishDecision):
        what = decision.kind
        facts += [
            ("Answer", decision.answer),
            ("Data", _json(decision.data) if decision.data else None),
        ]
    else:
        what = decision.kind
        facts.append(("Why", decision.reason))
    if step.result is not None:
        facts += _result(step.result)
    facts += [("Changed", change) for change in step.changes]
    if step.repeat_of is not None:
        facts.append(("Repeats", f"step {step.repeat_of}: same action on the same page"))
    facts.append(("Page after", step.url))
    parts = [_tag("h3", f"Step {step.index}: {what}" + (" (failed)" if step.failed else ""))]
    if step.error is not None:
        parts.append(_tag("p", step.error, "error"))
    parts.append(_facts(facts))
    if step.goal_check is not None:
        parts.append(_verdict(step.goal_check))
    parts.append(
        _screenshot(folder, step.screenshot, step.screenshot_error, f"Page after step {step.index}")
    )
    return _section("failed" if step.failed else "step", parts)


def _result(result: ActionResult) -> list[tuple[str, str | None]]:
    return [
        ("HTTP status", None if result.http_status is None else str(result.http_status)),
        ("Tab", result.tab),
        *(
            ("Dialog", f"{dialog.dialog_type}, {dialog.response}: {dialog.message}")
            for dialog in result.dialogs
        ),
        *(("Page error", error.message) for error in result.page_errors),
        ("Took", _seconds(result.duration_ms)),
    ]


def _handoff(handoff: HumanHandoff) -> str:
    facts = [
        ("Why", handoff.reason),
        ("Page", handoff.url),
        ("Outcome", handoff.outcome.replace("_", " ")),
        ("Page afterwards", handoff.resumed_url),
        ("Waited", _seconds(handoff.waited_ms)),
    ]
    return _section("handoff", [_tag("h3", "Handed to a person"), _facts(facts)])


def _verdict(verdict: GoalVerdict) -> str:
    criteria = "".join(
        _tag("li", f"{c.status}: {c.criterion} ({c.detail})") for c in verdict.criteria
    )
    status = verdict.status.replace("_", " ")
    return _tag("p", f"Goal check {status}: {verdict.reason}") + (
        f"<ul>{criteria}</ul>" if criteria else ""
    )


def _screenshot(folder: Path, name: str | None, error: str | None, alt: str) -> str:
    if name is None:
        return _tag("p", f"No screenshot: {error or 'none was recorded'}", "note")
    # run.json may come from someone else: it must not pull other files into the report.
    image = _read(folder / name) if Path(name).name == name else None
    if image is None:
        return _tag("p", f"No screenshot: {name} is not in the trace folder", "note")
    source = base64.b64encode(image).decode("ascii")
    return f'<img alt="{escape(alt)}" src="data:image/png;base64,{source}">'


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _facts(facts: list[tuple[str, str | None]]) -> str:
    rows = "".join(
        _tag("dt", name) + _tag("dd", value) for name, value in facts if value is not None
    )
    return f"<dl>{rows}</dl>"


def _section(css_class: str, parts: list[str]) -> str:
    return f'<section class="{css_class}">\n' + "\n".join(parts) + "\n</section>"


def _tag(name: str, text: str, css_class: str | None = None) -> str:
    """An element holding ``text``, escaped. Every text of a trace goes through here."""
    attribute = f' class="{css_class}"' if css_class else ""
    return f"<{name}{attribute}>{escape(text)}</{name}>"


def _json(value: dict[str, JsonValue]) -> str:
    return json.dumps(value, ensure_ascii=False)


def _seconds(milliseconds: int) -> str:
    return f"{milliseconds / 1000:.1f} s"
