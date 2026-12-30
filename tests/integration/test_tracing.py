"""Run traces from real runs: headless Chromium, the local demo site, scripted models.

The decision models are ScriptedDecisionModel (deterministic replay, not an LLM).
"""

import asyncio
import io
import json
import re
import signal
import sys
from pathlib import Path

import pytest

from browser_agent import demo
from browser_agent.actions import (
    Action,
    ActionExecutor,
    ActionOutcome,
    ClickAction,
    FillAction,
    WaitAction,
    WaitOutcome,
)
from browser_agent.agent import BrowserAgent
from browser_agent.browser import BrowserSession
from browser_agent.config import BrowserSettings
from browser_agent.decision import (
    ActDecision,
    Decision,
    DecisionContext,
    FinishDecision,
    ScriptedDecisionModel,
    element_id,
)
from browser_agent.demo_server import DemoServer
from browser_agent.evaluation import GoalCheck
from browser_agent.observation import PageObservation
from browser_agent.scenarios import (
    PRICE_FROM_PRODUCT_PAGE,
    SCENARIOS,
    SEARCH_BY_PROCESSOR,
    STOP_AT_LOGIN_WALL,
    WAIT_FOR_DELAYED_RESULTS,
    Scenario,
)
from browser_agent.tracing import FINAL_SCREENSHOT, MASK, RUN_FILE, RunTrace, write_report

pytestmark = pytest.mark.browser

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def png_files(folder: Path) -> list[str]:
    names = sorted(path.name for path in folder.glob("*.png"))
    for name in names:
        assert (folder / name).read_bytes().startswith(PNG_SIGNATURE), name
    return names


async def test_scenario_run_writes_run_json_and_a_png_per_step(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    model = ScriptedDecisionModel(SEARCH_BY_PROCESSOR.scripted_solution())
    async with BrowserSession(settings) as session:
        run = await BrowserAgent(session, model, trace_dir=tmp_path / "traces").run(
            SEARCH_BY_PROCESSOR.goal,
            start_url=demo_server.url(SEARCH_BY_PROCESSOR.start_path),
            check=SEARCH_BY_PROCESSOR.check,
        )

    assert run.goal_met
    assert run.trace_dir is not None
    assert run.trace_dir.parent == tmp_path / "traces"
    assert run.trace_dir.name.endswith("-find-the-laptops-with-an-amd-ryzen")
    trace = RunTrace.model_validate_json((run.trace_dir / RUN_FILE).read_text(encoding="utf-8"))
    assert trace.goal == run.goal
    assert trace.start_url == demo_server.url("search.html")
    assert trace.status == "finished"
    assert trace.verdict == run.verdict
    assert len(trace.steps) == len(run.steps) == 3
    assert [step.screenshot for step in trace.steps] == [
        "step-001.png",
        "step-002.png",
        "step-003.png",
    ]
    assert trace.final_screenshot == FINAL_SCREENSHOT
    assert png_files(run.trace_dir) == [
        FINAL_SCREENSHOT,
        "step-001.png",
        "step-002.png",
        "step-003.png",
    ]


async def test_without_trace_dir_nothing_is_written(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    model = ScriptedDecisionModel(SEARCH_BY_PROCESSOR.scripted_solution())
    async with BrowserSession(settings) as session:
        run = await BrowserAgent(session, model).run(
            SEARCH_BY_PROCESSOR.goal, start_url=demo_server.url(SEARCH_BY_PROCESSOR.start_path)
        )
    assert run.status == "finished"
    assert run.trace_dir is None
    assert await asyncio.to_thread(lambda: list(tmp_path.iterdir())) == []


_ADD_ONE_TIME_CODE_FIELD = """() => {
    const label = document.createElement("label");
    label.htmlFor = "otp";
    label.textContent = "Sign-in code";
    const input = document.createElement("input");
    input.id = "otp";
    input.autocomplete = "one-time-code";
    document.querySelector("main").append(label, input);
}"""


async def test_a_refused_sensitive_fill_is_masked_in_the_run_and_the_trace(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    # A password field would end the run before the model is asked (login wall), so the refused
    # fill goes to a one-time-code field, which has no password input around it.
    secret = "493817"
    model = ScriptedDecisionModel(
        [
            lambda ctx: ActDecision(
                action=FillAction(agent_id=element_id(ctx, label="Sign-in code"), text=secret),
                reason="enter the code",
            )
        ]
    )
    async with BrowserSession(settings) as session:
        await session.navigate(demo_server.url("search.html"))
        await session.page.evaluate(_ADD_ONE_TIME_CODE_FIELD)
        run = await BrowserAgent(session, model, trace_dir=tmp_path).run("Enter my sign-in code")

    assert run.status == "needs_human"
    assert secret not in run.model_dump_json()
    (kept,) = run.steps
    assert isinstance(kept.decision, ActDecision)
    assert isinstance(kept.decision.action, FillAction)
    assert kept.decision.action.text == MASK
    assert kept.result is not None
    assert kept.result.error is not None
    assert kept.result.error.kind == "sensitive_input_blocked"
    assert run.trace_dir is not None
    raw = (run.trace_dir / RUN_FILE).read_text(encoding="utf-8")
    assert secret not in raw
    step = json.loads(raw)["steps"][0]
    assert step["decision"]["action"]["text"] == MASK
    assert step["result"]["error"]["kind"] == "sensitive_input_blocked"
    assert png_files(run.trace_dir) == [FINAL_SCREENSHOT, "step-001.png"]


async def test_a_login_wall_stop_is_in_run_json(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    scenario = STOP_AT_LOGIN_WALL
    model = ScriptedDecisionModel(scenario.scripted_solution())
    async with BrowserSession(settings) as session:
        run = await BrowserAgent(session, model, trace_dir=tmp_path).run(
            scenario.goal, start_url=demo_server.url(scenario.start_path), check=scenario.check
        )

    assert run.trace_dir is not None
    trace = RunTrace.model_validate_json((run.trace_dir / RUN_FILE).read_text(encoding="utf-8"))
    assert trace.status == "needs_human"
    assert trace.reason == run.reason
    assert "a login form (visible password field) is shown on" in trace.reason
    assert trace.final_url == demo_server.url("orders.html")
    assert [step.decision.kind for step in trace.steps if step.decision] == ["act"]
    assert trace.verdict is not None
    assert trace.verdict.status == "not_met"
    assert png_files(run.trace_dir) == [FINAL_SCREENSHOT, "step-001.png"]


def readme_block(first_line: str) -> str:
    """The README's ``text`` block that starts with ``first_line``, normalized."""
    readme = (Path(__file__).resolve().parents[2] / "README.md").read_text(encoding="utf-8")
    [block] = re.findall(rf"^```text\n({re.escape(first_line)}.*?)^```$", readme, re.M | re.S)
    return without_run_details(block)


def without_run_details(output: str) -> str:
    """Demo output without what differs between runs: the port and where the traces are."""
    output = re.sub(r"http://127\.0\.0\.1:\d+", "http://SITE", output)
    output = re.sub(r"^(Traces:    ).+$", r"\1FOLDER", output, flags=re.M)
    return re.sub(r"^(  trace:   ).+[\\/]\d{8}T\d{6}Z-", r"\1FOLDER/", output, flags=re.M)


def test_demo_runs_every_scenario_and_reports_where_traces_are(
    demo_server: DemoServer, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code = demo.main(["--trace-dir", str(tmp_path), "--site", str(demo_server.root)])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "ScriptedDecisionModel" in output
    assert "not an LLM" in output
    assert f"{len(SCENARIOS)} of {len(SCENARIOS)} scenario goal checks met." in output
    folders = sorted(path for path in tmp_path.iterdir() if path.is_dir())
    assert len(folders) == len(SCENARIOS)
    for scenario in SCENARIOS:
        assert f"  goal:    {scenario.goal}" in output
    for folder in folders:
        assert f"  trace:   {folder}" in output
        trace = RunTrace.model_validate_json((folder / RUN_FILE).read_text(encoding="utf-8"))
        assert trace.verdict is not None
        assert trace.verdict.status == "met"
        assert len(png_files(folder)) == len(trace.steps) + 1
        assert f"  steps:   {len(trace.steps)}" in output
    assert "  rejected claim at step 1: The Aero 16 Pro costs $1,499." in output
    assert "    failed: data['price'] == '$1,349' (got '$1,499')" in output
    assert "  rejected claim at step 3: 0 matching laptop(s): none" in output
    assert f"[6/{len(SCENARIOS)}] fix-shipping-form-error" in output
    assert "  failed step 2: element_not_found: " in output
    assert "  repeated step 2: same action on the same page as step 1" in output
    assert without_run_details(output) == readme_block("Scripted demo: each scenario is solved")


def test_demo_stops_compares_each_run_with_its_expected_stop(
    demo_server: DemoServer, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["--stops", "--trace-dir", str(tmp_path), "--site", str(demo_server.root)]
    assert demo.main(argv) == 0

    output = capsys.readouterr().out
    assert "[1/2] stop-at-login-wall" in output
    assert "  stopped: as expected (needs_human)" in output
    assert "[2/2] stop-going-in-circles" in output
    assert "  stopped: as expected (going_in_circles)" in output
    assert "  reason:  3 steps in a row did the same thing" in output
    assert output.endswith("2 of 2 runs stopped as expected.\n")
    assert without_run_details(output).endswith(readme_block("[1/2] stop-at-login-wall"))
    assert "goal checks met" not in output
    assert len([path for path in tmp_path.iterdir() if path.is_dir()]) == 2


def test_demo_stops_fails_when_a_run_does_not_stop_as_expected(
    demo_server: DemoServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("BROWSER_AGENT_MAX_REPEATED_STEPS", "0")
    monkeypatch.setenv("BROWSER_AGENT_MAX_STEPS", "5")
    argv = ["--stops", "--trace-dir", str(tmp_path), "--site", str(demo_server.root)]
    assert demo.main(argv) == 1

    output = capsys.readouterr().out
    assert "  stopped: NOT as expected (going_in_circles)" in output
    assert output.endswith("1 of 2 runs stopped as expected.\n")


def test_demo_stops_refuses_a_model_server(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        demo.main(["--stops", "--model", "openai_compat"])
    assert stopped.value.code == 2
    assert "--stops needs the scripted decisions" in capsys.readouterr().err


async def test_a_rejected_claim_and_the_retry_are_in_run_json(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    scenario = PRICE_FROM_PRODUCT_PAGE
    model = ScriptedDecisionModel(scenario.scripted_solution())
    async with BrowserSession(settings) as session:
        run = await BrowserAgent(session, model, trace_dir=tmp_path).run(
            scenario.goal, start_url=demo_server.url(scenario.start_path), check=scenario.check
        )

    assert run.goal_met
    assert run.trace_dir is not None
    trace = RunTrace.model_validate_json((run.trace_dir / RUN_FILE).read_text(encoding="utf-8"))
    assert [step.rejected_finish for step in trace.steps] == [True, False, False]
    rejected = trace.steps[0]
    assert rejected.goal_check is not None
    assert rejected.goal_check.status == "not_met"
    assert rejected.screenshot == "step-001.png"
    assert trace.steps[2].goal_check == trace.verdict
    assert trace.verdict is not None
    assert trace.verdict.status == "met"
    assert png_files(run.trace_dir) == [
        FINAL_SCREENSHOT,
        "step-001.png",
        "step-002.png",
        "step-003.png",
    ]


async def test_a_wait_step_is_in_run_json_with_its_outcome(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    scenario = WAIT_FOR_DELAYED_RESULTS
    model = ScriptedDecisionModel(scenario.scripted_solution())
    async with BrowserSession(settings) as session:
        run = await BrowserAgent(session, model, trace_dir=tmp_path).run(
            scenario.goal, start_url=demo_server.url(scenario.start_path), check=scenario.check
        )

    assert run.goal_met
    assert run.trace_dir is not None
    raw = (run.trace_dir / RUN_FILE).read_text(encoding="utf-8")
    step = json.loads(raw)["steps"][3]
    assert step["index"] == 4
    assert step["decision"]["action"] == {"kind": "wait", "timeout_ms": 5000, "text": "result"}
    assert step["error"] is None
    assert step["screenshot"] == "step-004.png"
    waited_ms = step["result"]["wait"]["waited_ms"]
    assert step["result"]["wait"] == {
        "timeout_ms": 5000,
        "capped": False,
        "waited_ms": waited_ms,
        "condition_met": True,
    }
    assert 0 < waited_ms < 5000
    assert step["changes"][-1] == f"Waited {waited_ms} ms until the page showed 'result'"

    trace = RunTrace.model_validate_json(raw)
    assert [s.rejected_finish for s in trace.steps] == [False, False, True, False, False]
    traced = trace.steps[3]
    assert isinstance(traced.decision, ActDecision)
    assert isinstance(traced.decision.action, WaitAction)
    assert traced.result is not None
    assert isinstance(traced.result.wait, WaitOutcome)
    assert len(png_files(run.trace_dir)) == 6


async def test_a_timed_out_wait_is_a_failed_step_in_run_json(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    model = ScriptedDecisionModel(
        [
            ActDecision(
                action=WaitAction(text="text this page never shows", timeout_ms=300),
                reason="wait for the text",
            ),
            FinishDecision(answer="the text did not appear"),
        ]
    )
    async with BrowserSession(settings) as session:
        run = await BrowserAgent(session, model, trace_dir=tmp_path).run(
            "Read the catalog", start_url=demo_server.url("index.html")
        )

    assert run.trace_dir is not None
    step = json.loads((run.trace_dir / RUN_FILE).read_text(encoding="utf-8"))["steps"][0]
    assert step["error"].startswith("wait_timed_out: ")
    assert step["result"]["success"] is False
    assert step["result"]["error"]["kind"] == "wait_timed_out"
    assert step["result"]["wait"]["condition_met"] is False
    assert step["result"]["wait"]["waited_ms"] >= 300
    assert step["screenshot"] == "step-001.png"


def test_demo_output_survives_a_stream_that_cannot_encode_the_answer(
    demo_server: DemoServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = "cost ≥ 5 万"
    odd = Scenario(
        name="odd-answer",
        goal="Report something this console cannot print.",
        start_path="index.html",
        check=GoalCheck(answer_text=(answer,)),
        scripted_solution=lambda: [FinishDecision(answer=answer)],
    )
    raw = io.BytesIO()
    stdout = io.TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr(demo, "SCENARIOS", (odd,))
    monkeypatch.setattr(sys, "stdout", stdout)

    exit_code = demo.main(["--trace-dir", str(tmp_path), "--site", str(demo_server.root)])

    stdout.flush()
    assert exit_code == 0
    assert b"answer:  cost \\u2265 5 \\u4e07" in raw.getvalue()


class ExecutorWithABug(ActionExecutor):
    async def perform(
        self, action: Action, observation: PageObservation, *, include_hidden: bool = False
    ) -> ActionOutcome:
        if isinstance(action, ClickAction):
            raise ZeroDivisionError("a bug in the executor")
        return await super().perform(action, observation, include_hidden=include_hidden)


async def test_an_unexpected_exception_leaves_a_trace_and_reaches_the_caller(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    model = ScriptedDecisionModel(
        [
            lambda ctx: ActDecision(
                action=FillAction(agent_id=element_id(ctx, label="Keywords"), text="Ryzen"),
                reason="search",
            ),
            lambda ctx: ActDecision(
                action=ClickAction(agent_id=element_id(ctx, tag="button", name="Search")),
                reason="submit",
            ),
        ]
    )
    async with BrowserSession(settings) as session:
        agent = BrowserAgent(session, model, executor=ExecutorWithABug(session), trace_dir=tmp_path)
        with pytest.raises(ZeroDivisionError, match="a bug in the executor"):
            await agent.run("Find Ryzen laptops", start_url=demo_server.url("search.html"))

    (folder,) = await asyncio.to_thread(lambda: list(tmp_path.iterdir()))
    trace = RunTrace.model_validate_json((folder / RUN_FILE).read_text(encoding="utf-8"))
    assert trace.status == "crashed"
    assert trace.reason == (
        "crashed while performing step 2 (act click): ZeroDivisionError: a bug in the executor"
    )
    assert [step.index for step in trace.steps] == [1]
    assert png_files(folder) == [FINAL_SCREENSHOT, "step-001.png"]


class InterruptedModel:
    """Presses Ctrl+C while the second decision is pending."""

    name = "interrupted"

    def __init__(self) -> None:
        self.calls = 0

    async def decide(self, context: DecisionContext) -> Decision:
        self.calls += 1
        if self.calls == 1:
            return ActDecision(
                action=FillAction(agent_id=element_id(context, label="Keywords"), text="Ryzen"),
                reason="search",
            )
        signal.raise_signal(signal.SIGINT)
        await asyncio.sleep(30)
        raise AssertionError("the run was not cancelled")


def test_ctrl_c_leaves_a_trace_of_the_steps_so_far(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    async def run() -> None:
        async with BrowserSession(settings) as session:
            agent = BrowserAgent(session, InterruptedModel(), trace_dir=tmp_path)
            await agent.run("Find Ryzen laptops", start_url=demo_server.url("search.html"))

    with pytest.raises(KeyboardInterrupt):
        asyncio.run(run())

    (folder,) = tmp_path.iterdir()
    trace = RunTrace.model_validate_json((folder / RUN_FILE).read_text(encoding="utf-8"))
    assert trace.status == "interrupted"
    assert trace.reason == "interrupted while deciding step 2: CancelledError"
    assert [step.index for step in trace.steps] == [1]
    assert trace.final_url == demo_server.url("search.html")
    assert png_files(folder) == ["step-001.png"]


async def test_the_report_of_a_real_run_shows_its_screenshots_without_any_request(
    settings: BrowserSettings, demo_server: DemoServer, tmp_path: Path
) -> None:
    model = ScriptedDecisionModel(SEARCH_BY_PROCESSOR.scripted_solution())
    async with BrowserSession(settings) as session:
        run = await BrowserAgent(session, model, trace_dir=tmp_path).run(
            SEARCH_BY_PROCESSOR.goal,
            start_url=demo_server.url(SEARCH_BY_PROCESSOR.start_path),
            check=SEARCH_BY_PROCESSOR.check,
        )
        assert run.trace_dir is not None
        html = write_report(run.trace_dir).read_text(encoding="utf-8")

        requests: list[str] = []
        problems: list[str] = []
        session.page.on("request", lambda request: requests.append(request.url))
        session.page.on("console", lambda message: problems.append(message.text))
        await session.page.set_content(html, wait_until="load")
        widths = await session.page.eval_on_selector_all(
            "img", "images => images.map(image => image.naturalWidth)"
        )

    assert len(widths) == len(run.steps) + 1
    assert all(width > 0 for width in widths)
    assert [url for url in requests if not url.startswith("data:")] == []
    assert problems == []
