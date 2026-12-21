"""``python -m browser_agent run``: what is refused before a browser starts, and the output."""

import argparse
import asyncio
import io
import time
from pathlib import Path

import pytest

from browser_agent import cli
from browser_agent.actions import FillAction
from browser_agent.agent import AgentRun, HumanHandoff
from browser_agent.cli import (
    EXIT_NOT_STARTED,
    format_outcome,
    goal_check,
    human_helper,
    main,
    start_url,
)
from browser_agent.console import TerminalHelper
from browser_agent.decision import ActDecision, FinishDecision, StepRecord
from browser_agent.evaluation import GoalCheck, verify_goal

URL = "http://shop.test/"


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No local .env, no BROWSER_AGENT_* variables, and no browser."""
    monkeypatch.chdir(tmp_path)
    for name in ("MODEL", "BASE_URL", "API_KEY", "TIMEOUT_S"):
        monkeypatch.delenv(f"BROWSER_AGENT_LLM_{name}", raising=False)

    def no_browser(*args: object) -> None:
        raise AssertionError("a browser session was created")

    monkeypatch.setattr(cli, "BrowserSession", no_browser)


@pytest.mark.parametrize(
    ("value", "problem"),
    [
        ("shop.test", "must be a full http:// or https:// URL"),
        ("file:///etc/passwd", "must be a full http:// or https:// URL"),
        ("http://", "must be a full http:// or https:// URL"),
        ("http://[shop", "not a valid URL"),
        ("https://user:hunter2@shop.test/", "must not contain a user name or password"),
    ],
)
def test_unusable_start_urls_are_rejected(value: str, problem: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError) as caught:
        start_url(value)
    assert problem in str(caught.value)
    assert "hunter2" not in str(caught.value)


@pytest.mark.parametrize("argv", [["run", "goal"], ["run", "  ", "--start-url", URL], []])
def test_usage_errors_exit_with_2(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(argv)
    assert caught.value.code == EXIT_NOT_STARTED


@pytest.mark.parametrize(
    ("option", "problem"),
    [
        (["--expect-url", "laptops/["], "not a valid regular expression"),
        (["--expect-url", " "], "must not be empty"),
        (["--expect-text", " "], "must not be empty"),
        (["--expect-answer", ""], "must not be empty"),
    ],
)
def test_unusable_expectations_are_usage_errors(
    option: list[str], problem: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["run", "goal", "--start-url", URL, *option])
    assert caught.value.code == EXIT_NOT_STARTED
    assert f"argument {option[0]}: {problem}" in capsys.readouterr().err


def test_expectations_become_one_goal_check() -> None:
    parse = cli._parser().parse_args
    argv = ["run", "goal", "--start-url", URL]
    assert goal_check(parse(argv)) is None
    argv += ["--expect-text", "In stock", "--expect-text", "$999", "--expect-answer", "Pico"]
    assert goal_check(parse([*argv, "--expect-url", r"laptops/\w+"])) == GoalCheck(
        url_pattern=r"laptops/\w+", page_text=("In stock", "$999"), answer_text=("Pico",)
    )


def test_a_missing_model_name_is_reported(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "goal", "--start-url", URL]) == EXIT_NOT_STARTED
    assert "set BROWSER_AGENT_LLM_MODEL" in capsys.readouterr().err


def test_invalid_settings_are_named_without_their_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BROWSER_AGENT_LLM_BASE_URL", "not-a-url-sk-fake")
    assert main(["run", "goal", "--start-url", URL]) == EXIT_NOT_STARTED
    err = capsys.readouterr().err
    assert "base_url" in err
    assert "sk-fake" not in err


def test_an_unreachable_server_stops_before_the_browser(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BROWSER_AGENT_LLM_MODEL", "test-model")
    monkeypatch.setenv("BROWSER_AGENT_LLM_BASE_URL", "http://127.0.0.1:9/v1")
    assert main(["run", "goal", "--start-url", URL]) == EXIT_NOT_STARTED
    err = capsys.readouterr().err
    assert "model server not usable: could not reach http://127.0.0.1:9/v1/models" in err
    assert "Traceback" not in err


def test_a_trace_dir_that_is_a_file_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BROWSER_AGENT_LLM_MODEL", "test-model")
    occupied = tmp_path / "file"
    occupied.write_text("", encoding="utf-8")
    argv = ["run", "goal", "--start-url", URL, "--trace-dir", str(occupied)]
    assert main(argv) == EXIT_NOT_STARTED
    assert "cannot use --trace-dir" in capsys.readouterr().err


def test_the_outcome_lists_steps_without_the_text_that_was_typed() -> None:
    fill = ActDecision(
        action=FillAction(agent_id="e1", text="typed-text"), reason="fill in the code"
    )
    run = AgentRun(
        goal="Find it",
        status="finished",
        reason="the model reported the goal as achieved",
        answer="Found",
        data={"count": 2},
        steps=(
            StepRecord(index=1, error="not valid JSON", url=URL),
            StepRecord(index=2, decision=fill, error="sensitive_input_blocked: no", url=URL),
            StepRecord(index=3, decision=FinishDecision(answer="Found"), url=URL),
        ),
        final_url=URL,
        duration_ms=1,
    )
    output = format_outcome(run)
    assert "  1. invalid answer [failed: not valid JSON]" in output
    assert "  2. fill: fill in the code [failed: sensitive_input_blocked: no]" in output
    assert "  3. finish" in output
    assert "typed-text" not in output
    assert 'Data:   {"count": 2}' in output
    assert output.endswith("Not verified: this is the model's claim; no goal check was given.")


def test_the_outcome_shows_the_goal_check_instead_of_the_unverified_note() -> None:
    check = GoalCheck(url_pattern="/laptops/", answer_text=("Pico 12",))
    verdict = verify_goal(check, answer="The Pico 12", data={}, observation=None)
    run = AgentRun(
        goal="Find it",
        status="finished",
        reason="the model reported the goal as achieved",
        answer="The Pico 12",
        final_url=URL,
        duration_ms=1,
        verdict=verdict,
    )
    output = format_outcome(run)
    assert "Check:  unverifiable (1 of 2 criteria could not be checked: " in output
    assert "  unverifiable: url matches //laptops// (no final page was observed)" in output
    assert "  passed: answer mentions 'Pico 12' (found in the answer)" in output
    assert "Not verified" not in output


def test_the_outcome_ends_with_the_run_warnings() -> None:
    run = AgentRun(
        goal="Find it",
        status="finished",
        reason="the model reported the goal as achieved",
        answer="The Pico 12",
        final_url=URL,
        duration_ms=1,
        warnings=("the start page already meets every page criterion of the goal check",),
    )
    assert format_outcome(run).splitlines()[-1] == (
        "Warning: the start page already meets every page criterion of the goal check"
    )


def test_the_outcome_lists_hand_offs_to_a_person() -> None:
    login = "a login form (visible password field) is shown; a human must sign in"
    run = AgentRun(
        goal="Find it",
        status="needs_human",
        reason=f"{login}; the person ended the run",
        final_url=URL,
        duration_ms=1,
        handoffs=(
            HumanHandoff(
                after_step=0,
                reason=login,
                url=URL,
                outcome="resumed",
                resumed_url=f"{URL}home",
                waited_ms=5,
            ),
            HumanHandoff(
                after_step=2,
                reason=login,
                url=URL,
                outcome="still_blocked",
                resumed_url=URL,
                waited_ms=5,
            ),
            HumanHandoff(after_step=2, reason=login, url=URL, outcome="stopped", waited_ms=5),
        ),
    )
    lines = format_outcome(run).splitlines()
    assert f"Handed to a person at the start ({URL}): done, continued on {URL}home" in lines
    assert (
        f"Handed to a person after step 2 ({URL}): done, but the page still needed a person"
        in lines
    )
    assert f"Handed to a person after step 2 ({URL}): the person ended the run" in lines


class Tty(io.StringIO):
    """Test double: an input stream that says it is a terminal."""

    def isatty(self) -> bool:
        return True


def test_only_a_visible_window_and_a_terminal_get_a_person() -> None:
    assert isinstance(human_helper(headed=True, stdin=Tty()), TerminalHelper)
    assert human_helper(headed=False, stdin=Tty()) is None
    assert human_helper(headed=True, stdin=io.StringIO()) is None


@pytest.mark.parametrize(
    ("typed", "continues"),
    [
        ("\n", True),
        ("ok\n", True),
        ("stop\n", False),
        (" STOP \n", False),
        ("q\n", False),
        ("", False),
    ],
)
def test_the_terminal_helper_reads_the_answer(typed: str, continues: bool) -> None:
    out = io.StringIO()
    helper = TerminalHelper(stdin=io.StringIO(typed), stdout=out)

    assert asyncio.run(helper("a CAPTCHA is shown on x; a human must handle it", URL)) is continues
    assert out.getvalue().startswith(
        "\nNeeds you: a CAPTCHA is shown on x; a human must handle it."
    )
    assert "the agent does not type into it" in out.getvalue()


def test_a_cancelled_question_does_not_wait_for_the_input_thread() -> None:
    class Blocking(io.StringIO):
        def readline(self, size: int | None = -1, /) -> str:
            time.sleep(30)
            return "\n"

    helper = TerminalHelper(stdin=Blocking(), stdout=io.StringIO())

    async def scenario() -> None:
        async with asyncio.timeout(0.2):
            await helper("reason", URL)

    begin = time.perf_counter()
    with pytest.raises(TimeoutError):
        asyncio.run(scenario())
    assert time.perf_counter() - begin < 5, "the run ends without joining the input thread"
