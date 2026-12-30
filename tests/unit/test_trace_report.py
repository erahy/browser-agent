"""``report.html``: what it shows, and that nothing in a trace can become markup or a request."""

import base64
import json
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest

from browser_agent.actions import ActionFailure, ActionResult, ClickAction, NavigateAction
from browser_agent.browser.events import DialogEvent
from browser_agent.cli import EXIT_FINISHED, EXIT_NOT_STARTED, main
from browser_agent.decision import ActDecision, FinishDecision
from browser_agent.decision.models import HumanHandoff
from browser_agent.decision.plan import Plan
from browser_agent.evaluation import CriterionResult, GoalVerdict
from browser_agent.tracing import REPORT_FILE, RUN_FILE, RunTrace, TracedStep, write_report

URL = "http://127.0.0.1:8000/search.html"
PNG = b"\x89PNG\r\n\x1a\nfake"
HOSTILE = "</p><script>alert(1)</script><img src=http://evil.test/x onerror='alert(2)'>\"&"


class Page(HTMLParser):
    """The tags, attributes and visible text of a report."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.attributes: list[tuple[str, str]] = []
        self._text: list[str] = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.attributes += [(name, value or "") for name, value in attrs]

    def handle_data(self, data: str) -> None:
        self._text.append(data)

    @property
    def text(self) -> str:
        return " ".join(" ".join(self._text).split())


def click_step(index: int = 1, **overrides: Any) -> TracedStep:
    values: dict[str, Any] = {
        "index": index,
        "decision": ActDecision(action=ClickAction(agent_id="e7"), reason="open the first result"),
        "changes": ("the page navigated",),
        "url": URL,
        "screenshot": None,
    }
    return TracedStep(**{**values, **overrides})


def run_trace(**overrides: Any) -> RunTrace:
    values: dict[str, Any] = {
        "goal": "Find laptops",
        "start_url": URL,
        "model": "scripted",
        "started_at": datetime(2026, 12, 23, 10, 0, tzinfo=UTC),
        "status": "finished",
        "reason": "the model reported the goal as achieved",
        "answer": "2 laptops",
        "data": {"count": 2},
        "final_url": URL,
        "duration_ms": 1234,
        "verdict": None,
        "steps": (),
        "final_screenshot": None,
    }
    return RunTrace(**{**values, **overrides})


def report(folder: Path, trace: RunTrace) -> str:
    (folder / RUN_FILE).write_text(trace.model_dump_json(), encoding="utf-8")
    path = write_report(folder)
    assert path == folder / REPORT_FILE
    return path.read_text(encoding="utf-8")


def test_report_shows_the_run_from_goal_to_verdict(tmp_path: Path) -> None:
    refused = ActionFailure(kind="element_not_found", message="e9 is gone", agent_id="e9")
    action = ClickAction(agent_id="e9")
    failed_step = click_step(
        2,
        decision=ActDecision(action=action, reason="open the second result"),
        result=ActionResult(
            action=action,
            success=False,
            error=refused,
            url_before=URL,
            url_after=URL,
            navigated=False,
            duration_ms=3,
            dialogs=(
                DialogEvent(
                    dialog_type="alert",
                    message="Sale ends today",
                    default_value="",
                    page_url=URL,
                    response="dismissed",
                ),
            ),
        ),
        error="element_not_found: e9 is gone",
    )
    trace = run_trace(
        plan=Plan(steps=("search", "compare"), current=2, set_at_step=1),
        steps=(
            click_step(),
            failed_step,
            click_step(3, decision=None, error="not valid JSON"),
            click_step(4, decision=FinishDecision(answer="2 laptops", data={"count": 2})),
        ),
        verdict=GoalVerdict(
            status="met",
            reason="all 1 criteria passed",
            criteria=(
                CriterionResult(criterion="answer mentions '2'", status="passed", detail="found"),
            ),
        ),
        warnings=("the start page already meets the check",),
        start_notes=("Page error: boom on load",),
        handoffs=(
            HumanHandoff(
                after_step=2,
                reason="a login form is shown",
                url=URL,
                outcome="resumed",
                resumed_url=URL + "?in",
                waited_ms=5000,
            ),
        ),
    )

    text = Page(report(tmp_path, trace)).text

    for expected in (
        "Find laptops",
        "finished",
        "the model reported the goal as achieved",
        "scripted",
        "2026-12-23 10:00:00 UTC",
        "1.2 s",
        "compare",
        "open the first result",
        "the page navigated",
        "element_not_found: e9 is gone",
        "Sale ends today",
        "invalid answer",
        "not valid JSON",
        "met",
        "answer mentions '2'",
        "the start page already meets the check",
        "Page error: boom on load",
        "a login form is shown",
        "resumed",
    ):
        assert expected in text, expected
    order = [text.index(part) for part in ("Step 2", "a login form is shown", "Step 3")]
    assert order == sorted(order), "a hand-off is shown after the step it followed"


def test_a_claim_without_a_goal_check_is_called_unverified(tmp_path: Path) -> None:
    text = Page(report(tmp_path, run_trace())).text
    assert "Not verified" in text


def test_text_from_pages_and_models_never_becomes_markup(tmp_path: Path) -> None:
    trace = run_trace(
        goal=HOSTILE,
        start_url=HOSTILE,
        model=HOSTILE,
        reason=HOSTILE,
        answer=HOSTILE,
        data={HOSTILE: HOSTILE},
        final_url="javascript:alert(3)",
        plan=Plan(steps=(HOSTILE,), set_at_step=1),
        steps=(
            click_step(
                decision=ActDecision(
                    action=NavigateAction(url="http://evil.test/?q=<script>"), reason=HOSTILE
                ),
                changes=(HOSTILE,),
                error=HOSTILE,
                url=HOSTILE,
                screenshot_error=HOSTILE,
            ),
        ),
        verdict=GoalVerdict(
            status="not_met",
            reason=HOSTILE,
            criteria=(CriterionResult(criterion=HOSTILE, status="failed", detail=HOSTILE),),
        ),
        warnings=(HOSTILE,),
        start_notes=(HOSTILE,),
        handoffs=(
            HumanHandoff(after_step=0, reason=HOSTILE, url=HOSTILE, outcome="stopped", waited_ms=1),
        ),
        final_screenshot_error=HOSTILE,
    )

    page = Page(report(tmp_path, trace))

    assert not {"script", "img", "a", "iframe", "link", "form"} & set(page.tags)
    assert not [name for name, _ in page.attributes if name.startswith("on")]
    assert "<script>alert(1)</script>" in page.text, "hostile text is shown, as text"


def test_screenshots_are_embedded_and_the_page_may_load_nothing_else(tmp_path: Path) -> None:
    (tmp_path / "step-001.png").write_bytes(PNG)
    html = report(tmp_path, run_trace(steps=(click_step(screenshot="step-001.png"),)))

    page = Page(html)
    sources = [value for name, value in page.attributes if name == "src"]
    assert sources == ["data:image/png;base64," + base64.b64encode(PNG).decode()]
    policy = next(v for n, v in page.attributes if n == "content" and "default-src" in v)
    assert policy == "default-src 'none'; img-src data:; style-src 'unsafe-inline'"


@pytest.mark.parametrize("name", ["../secret.png", "sub/secret.png", "missing.png", ".."])
def test_only_files_of_the_trace_folder_are_embedded(tmp_path: Path, name: str) -> None:
    folder = tmp_path / "trace"
    (folder / "sub").mkdir(parents=True)
    (tmp_path / "secret.png").write_bytes(PNG)
    (folder / "sub" / "secret.png").write_bytes(PNG)

    page = Page(report(folder, run_trace(steps=(click_step(screenshot=name),))))

    assert "img" not in page.tags
    assert f"No screenshot: {name} is not in the trace folder" in page.text


def test_a_crashed_run_shows_where_it_stopped(tmp_path: Path) -> None:
    trace = run_trace(
        status="crashed",
        reason="crashed while performing step 2 (act fill): RuntimeError: Protocol error",
        answer=None,
        data={},
        steps=(click_step(),),
        final_screenshot_error="TimeoutError: no message",
    )
    text = Page(report(tmp_path, trace)).text
    assert "crashed while performing step 2 (act fill)" in text
    assert "No screenshot: TimeoutError: no message" in text
    assert "Not verified" not in text, "there is no claim to verify"


def test_an_older_trace_without_the_optional_fields_still_renders(tmp_path: Path) -> None:
    document = json.loads(run_trace(steps=(click_step(),)).model_dump_json())
    document["format_version"] = 1
    for name in ("plan", "warnings", "start_notes", "handoffs", "final_screenshot_error"):
        del document[name]
    (tmp_path / RUN_FILE).write_text(json.dumps(document), encoding="utf-8")

    assert "Find laptops" in Page(write_report(tmp_path).read_text(encoding="utf-8")).text


def test_trace_command_writes_the_report_and_prints_its_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / RUN_FILE).write_text(run_trace().model_dump_json(), encoding="utf-8")
    assert main(["trace", str(tmp_path)]) == EXIT_FINISHED
    assert capsys.readouterr().out.strip() == str(tmp_path / REPORT_FILE)


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (None, "cannot read or write the trace"),
        ("{}", "is not a run trace"),
        ("not json sk-fake", "is not a run trace"),
    ],
)
def test_trace_command_refuses_a_folder_without_a_readable_trace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str | None, problem: str
) -> None:
    if content is not None:
        (tmp_path / RUN_FILE).write_text(content, encoding="utf-8")
    assert main(["trace", str(tmp_path)]) == EXIT_NOT_STARTED
    err = capsys.readouterr().err
    assert problem in err
    assert "sk-fake" not in err
    assert not (tmp_path / REPORT_FILE).exists()
