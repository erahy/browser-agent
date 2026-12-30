import asyncio
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from browser_agent.actions import ActionFailure, ActionResult, ClickAction, FillAction
from browser_agent.agent import AgentRun
from browser_agent.config import BrowserSettings
from browser_agent.decision import ActDecision, FinishDecision, StepRecord
from browser_agent.evaluation import CriterionResult, GoalVerdict
from browser_agent.observation.models import InteractiveElement, PageObservation, PageSignals
from browser_agent.tracing import (
    FINAL_SCREENSHOT,
    MASK,
    RUN_FILE,
    RunTrace,
    RunTraceRecorder,
    TraceWriter,
    mask_step,
    slugify,
)
from browser_agent.tracing import writer as writer_module

URL = "http://127.0.0.1:8000/account.html"
SECRET = "hunter2-secret"
NOW = datetime(2026, 12, 9, 10, 15, 30, tzinfo=UTC)


def element(agent_id: str, *, masked: bool = False) -> InteractiveElement:
    return InteractiveElement(
        agent_id=agent_id,
        tag="input",
        role="textbox",
        name="Password" if masked else "Email",
        label="Password" if masked else "Email",
        placeholder=None,
        input_type="password" if masked else "email",
        href=None,
        value="",
        value_masked=masked,
        checked=None,
        visible=True,
        in_viewport=True,
        enabled=True,
    )


def observation(*elements: InteractiveElement) -> PageObservation:
    return PageObservation(
        document_id="doc-1",
        url=URL,
        title="Sign in",
        text="Sign in Email Password",
        text_truncated=False,
        elements=elements,
        interactive_total=len(elements),
        interactive_visible=len(elements),
        elements_truncated=False,
        signals=PageSignals(has_password_field=True, likely_captcha=False, captcha_markers=()),
    )


def fill_step(agent_id: str, *, error: ActionFailure | None = None) -> StepRecord:
    action = FillAction(agent_id=agent_id, text=SECRET)
    result = ActionResult(
        action=action,
        success=error is None,
        error=error,
        url_before=URL,
        url_after=URL,
        navigated=False,
        duration_ms=3,
    )
    return StepRecord(
        index=1,
        decision=ActDecision(action=action, reason="type it"),
        result=result,
        error=None if error is None else f"{error.kind}: {error.message}",
        url=URL,
    )


async def write_png(path: Path) -> bytes:
    await asyncio.to_thread(path.write_bytes, b"\x89PNG fake")
    return b""


async def broken_screenshot(path: Path) -> bytes:
    raise RuntimeError("Target page, context or browser has been closed\nCall log: ...")


def writer(tmp_path: Path, *, now: datetime = NOW) -> TraceWriter:
    return TraceWriter(tmp_path / "traces", clock=lambda: now)


def begin(tmp_path: Path, goal: str = "Find laptops", **kwargs: Any) -> RunTraceRecorder:
    return writer(tmp_path).begin(
        goal,
        start_url=kwargs.get("start_url", "http://127.0.0.1:8000/search.html"),
        model="scripted",
        screenshot=kwargs.get("screenshot", write_png),
    )


def finished_run(steps: tuple[StepRecord, ...]) -> AgentRun:
    return AgentRun(
        goal="Find laptops",
        status="finished",
        reason="the model reported the goal as achieved",
        answer="2 laptops",
        data={"count": 2, "models": ["Lumen 13", "Lumen 15 Studio"]},
        steps=steps,
        final_url=URL,
        duration_ms=42,
        verdict=GoalVerdict(
            status="met",
            reason="all 1 criteria passed",
            criteria=(
                CriterionResult(criterion="data['count'] == 2", status="passed", detail="ok"),
            ),
        ),
    )


@pytest.mark.parametrize(
    ("goal", "slug"),
    [
        ("Find the laptops with an AMD Ryzen processor", "find-the-laptops-with-an-amd-ryzen"),
        ("Cost <= $1,000?", "cost-1-000"),
        ('a\\b/c:d*e?f"g<h>i|j', "a-b-c-d-e-f-g-h-i-j"),
        ("Café crème brûlée", "cafe-creme-brulee"),
        ("   ", "run"),
        ("???", "run"),
        ("日本語のゴール", "run"),
        ("x" * 100, "x" * 40),
    ],
)
def test_slugify_is_windows_safe_and_bounded(goal: str, slug: str) -> None:
    assert slugify(goal) == slug


def test_slugify_cuts_at_a_word_boundary() -> None:
    slug = slugify("Open the Terra 14 Rugged product page and report its processor")
    assert slug == "open-the-terra-14-rugged-product-page"
    assert len(slug) <= 40


def test_folder_is_named_after_utc_start_and_goal(tmp_path: Path) -> None:
    local = NOW.astimezone(timezone(timedelta(hours=2)))
    recorder = writer(tmp_path, now=local).begin(
        "Find laptops!", start_url=None, model="scripted", screenshot=write_png
    )
    assert recorder.folder == tmp_path / "traces" / "20261209T101530Z-find-laptops"
    assert recorder.folder.is_dir()


def test_same_second_and_goal_gets_a_numbered_folder(tmp_path: Path) -> None:
    folders = [begin(tmp_path).folder.name for _ in range(3)]
    assert folders == [
        "20261209T101530Z-find-laptops",
        "20261209T101530Z-find-laptops-2",
        "20261209T101530Z-find-laptops-3",
    ]


def test_default_base_dir_is_under_the_artifacts_dir(tmp_path: Path) -> None:
    settings = BrowserSettings(artifacts_dir=tmp_path / "artifacts")
    assert TraceWriter.for_settings(settings).base_dir == tmp_path / "artifacts" / "traces"


async def test_run_json_round_trips_with_screenshot_names(tmp_path: Path) -> None:
    recorder = begin(tmp_path)
    page = observation(element("e1"))
    click = StepRecord(
        index=1, decision=ActDecision(action=ClickAction(agent_id="e1"), reason="go"), url=URL
    )
    finish = StepRecord(index=2, decision=FinishDecision(answer="2 laptops"), url=URL)
    await recorder.record_step(click, page)
    await recorder.record_step(finish, page)
    run = finished_run((click, finish))

    trace = await recorder.finish(run)

    raw = (recorder.folder / RUN_FILE).read_text(encoding="utf-8")
    assert RunTrace.model_validate_json(raw) == trace
    document = json.loads(raw)
    assert document["format_version"] == 3
    assert document["goal"] == "Find laptops"
    assert document["start_url"] == "http://127.0.0.1:8000/search.html"
    assert document["model"] == "scripted"
    assert document["started_at"] == "2026-12-09T10:15:30Z"
    assert document["status"] == "finished"
    assert document["verdict"]["status"] == "met"
    assert document["verdict"]["criteria"][0]["status"] == "passed"
    assert [s["screenshot"] for s in document["steps"]] == ["step-001.png", "step-002.png"]
    assert document["steps"][0]["decision"]["action"] == {"kind": "click", "agent_id": "e1"}
    assert document["final_screenshot"] == FINAL_SCREENSHOT
    assert sorted(p.name for p in recorder.folder.iterdir()) == [
        FINAL_SCREENSHOT,
        RUN_FILE,
        "step-001.png",
        "step-002.png",
    ]
    assert [StepRecord.model_validate(dict(step)) for step in trace.steps] == [click, finish]


async def test_a_failed_screenshot_is_recorded_and_the_trace_still_written(
    tmp_path: Path,
) -> None:
    recorder = begin(tmp_path, screenshot=broken_screenshot)
    step = StepRecord(index=1, decision=FinishDecision(answer="done"), url=URL)

    traced = await recorder.record_step(step, observation())
    trace = await recorder.finish(finished_run((step,)))

    assert traced.screenshot is None
    assert traced.screenshot_error == (
        "RuntimeError: Target page, context or browser has been closed"
    )
    assert trace.final_screenshot is None
    assert trace.final_screenshot_error == traced.screenshot_error
    document = json.loads((recorder.folder / RUN_FILE).read_text(encoding="utf-8"))
    assert document["steps"][0]["screenshot"] is None
    assert list(recorder.folder.iterdir()) == [recorder.folder / RUN_FILE]


async def test_fill_into_a_masked_field_is_masked_in_the_trace(tmp_path: Path) -> None:
    recorder = begin(tmp_path)
    step = fill_step("e2")

    await recorder.record_step(step, observation(element("e1"), element("e2", masked=True)))
    await recorder.finish(finished_run((step,)))

    raw = (recorder.folder / RUN_FILE).read_text(encoding="utf-8")
    assert SECRET not in raw
    document = json.loads(raw)
    assert document["steps"][0]["decision"]["action"]["text"] == MASK
    assert document["steps"][0]["result"]["action"]["text"] == MASK


def test_fill_refused_as_sensitive_is_masked_even_if_the_page_did_not_mask_it() -> None:
    refusal = ActionFailure(
        kind="sensitive_input_blocked", message="a human has to fill it", agent_id="e1"
    )
    masked = mask_step(fill_step("e1", error=refusal), observation(element("e1")))

    assert isinstance(masked.decision, ActDecision)
    assert isinstance(masked.decision.action, FillAction)
    assert masked.decision.action.text == MASK
    assert masked.result is not None
    assert masked.result.error == refusal


def test_ordinary_fills_are_kept() -> None:
    step = fill_step("e1")
    assert mask_step(step, observation(element("e1"))) is step


async def test_a_rejected_finish_claim_is_traced_with_its_goal_check(tmp_path: Path) -> None:
    recorder = begin(tmp_path)
    page = observation()
    verdict = GoalVerdict(
        status="not_met",
        reason="1 of 1 criteria failed: data['count'] == 2",
        criteria=(
            CriterionResult(
                criterion="data['count'] == 2",
                status="failed",
                detail="got 3",
                feedback="data['count'] has a wrong value: got 3",
            ),
        ),
    )
    rejected = StepRecord(
        index=1,
        decision=FinishDecision(answer="3 laptops", data={"count": 3}),
        error="finish claim rejected by the goal check: 1 of 1 criteria not met",
        url=URL,
        goal_check=verdict,
    )
    accepted = StepRecord(
        index=2, decision=FinishDecision(answer="2 laptops"), url=URL, goal_check=verdict
    )
    await recorder.record_step(rejected, page)
    await recorder.record_step(accepted, page)

    trace = await recorder.finish(finished_run((rejected, accepted)))

    raw = (recorder.folder / RUN_FILE).read_text(encoding="utf-8")
    assert RunTrace.model_validate_json(raw) == trace
    step = json.loads(raw)["steps"][0]
    assert step["error"] == "finish claim rejected by the goal check: 1 of 1 criteria not met"
    assert step["goal_check"]["status"] == "not_met"
    assert step["goal_check"]["criteria"][0] == {
        "criterion": "data['count'] == 2",
        "status": "failed",
        "detail": "got 3",
        "feedback": "data['count'] has a wrong value: got 3",
    }
    assert trace.steps[0].rejected_finish
    assert not trace.steps[1].rejected_finish


def test_steps_written_before_goal_checks_existed_still_load() -> None:
    old = {"index": 1, "decision": {"kind": "finish", "answer": "done"}, "url": URL}
    step = StepRecord.model_validate(old)
    assert step.goal_check is None
    assert not step.rejected_finish


def written(recorder: RunTraceRecorder) -> RunTrace:
    return RunTrace.model_validate_json((recorder.folder / RUN_FILE).read_text(encoding="utf-8"))


async def test_a_crashed_run_is_written_with_its_steps(tmp_path: Path) -> None:
    recorder = begin(tmp_path)
    step = StepRecord(
        index=1, decision=ActDecision(action=ClickAction(agent_id="e1"), reason="go"), url=URL
    )
    await recorder.record_step(step, observation(element("e1")))

    await recorder.abandon(
        RuntimeError(f"Locator.fill: Protocol error\nCall log:\n  - fill({SECRET!r})"),
        doing="performing step 2 (act fill)",
        plan=None,
        duration_ms=7,
        warnings=("checked too early",),
        start_notes=("Page error: boom on load",),
    )

    trace = written(recorder)
    assert trace.status == "crashed"
    assert trace.warnings == ("checked too early",)
    assert trace.start_notes == ("Page error: boom on load",)
    assert trace.reason == (
        "crashed while performing step 2 (act fill): RuntimeError: Locator.fill: Protocol error"
    )
    assert [s.screenshot for s in trace.steps] == ["step-001.png"]
    assert trace.final_url == URL
    assert trace.final_screenshot == FINAL_SCREENSHOT
    assert (trace.answer, trace.verdict, trace.duration_ms) == (None, None, 7)
    assert SECRET not in (recorder.folder / RUN_FILE).read_text(encoding="utf-8")


@pytest.mark.parametrize("error", [asyncio.CancelledError(), KeyboardInterrupt()])
async def test_an_interrupted_run_is_written_without_a_final_screenshot(
    tmp_path: Path, error: BaseException
) -> None:
    recorder = begin(tmp_path)

    await recorder.abandon(error, doing="deciding step 1", plan=None, duration_ms=7)

    trace = written(recorder)
    assert trace.status == "interrupted"
    assert trace.reason == f"interrupted while deciding step 1: {type(error).__name__}"
    assert trace.steps == ()
    assert trace.final_url is None
    assert trace.final_screenshot is None
    assert trace.final_screenshot_error == "not taken: the run was interrupted"


async def test_a_browser_that_does_not_answer_cannot_hold_up_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def hang(path: Path) -> None:
        await asyncio.sleep(60)

    monkeypatch.setattr(writer_module, "CRASH_SCREENSHOT_TIMEOUT_S", 0.05)
    recorder = begin(tmp_path, screenshot=hang)

    await recorder.abandon(ValueError("boom"), doing="deciding step 1", plan=None, duration_ms=7)

    trace = written(recorder)
    assert trace.final_screenshot is None
    assert trace.final_screenshot_error == "TimeoutError: no message"


async def test_a_trace_that_cannot_be_written_does_not_hide_the_crash(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    recorder = begin(tmp_path)
    (recorder.folder / RUN_FILE).mkdir()

    await recorder.abandon(ValueError("boom"), doing="deciding step 1", plan=None, duration_ms=7)

    assert "the trace of the crashed run could not be written" in caplog.text


async def test_a_version_1_trace_still_loads(tmp_path: Path) -> None:
    recorder = begin(tmp_path)
    trace = await recorder.finish(finished_run(()))
    old = {**trace.model_dump(mode="json"), "format_version": 1}
    assert RunTrace.model_validate(old).status == "finished"


async def test_run_warnings_are_traced_and_older_traces_load_without_them(
    tmp_path: Path,
) -> None:
    recorder = begin(tmp_path)
    run = finished_run(()).model_copy(update={"warnings": ("checked too early",)})
    await recorder.finish(run)
    document = json.loads((recorder.folder / RUN_FILE).read_text(encoding="utf-8"))
    assert document["warnings"] == ["checked too early"]
    del document["warnings"]
    assert RunTrace.model_validate(document).warnings == ()
