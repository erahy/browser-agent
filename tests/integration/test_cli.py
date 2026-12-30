"""``python -m browser_agent run`` as a process: real Chromium, the demo site, a scripted server.

The "model server" is a localhost HTTP server that replies with prepared chat completions; it is
not a language model. The tests cover the command's wiring, not how well a model browses.
"""

import json
import os
import re
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from browser_agent.cli import EXIT_INTERRUPTED, main
from browser_agent.demo_server import DemoServer
from browser_agent.tracing import RunTrace

pytestmark = pytest.mark.browser

type Reply = Callable[[str], dict[str, Any] | None]
"""Gives the decision for a rendered prompt; None makes the server answer HTTP 400."""


def element_in_prompt(prompt: str, tag: str, name: str) -> str:
    match = re.search(rf"^\[(e\d+)\] {tag}\b[^\n]*\"{re.escape(name)}\"", prompt, re.MULTILINE)
    assert match is not None, f"no {tag} {name!r} in the prompt"
    return match.group(1)


class ModelServer:
    """Replies to the n-th chat-completions request with the n-th reply."""

    def __init__(self) -> None:
        self.replies: list[Reply] = []
        self.prompts: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.answer(200, {"data": [{"id": "test-model"}]})

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                prompt: str = body["messages"][1]["content"]
                outer.prompts.append(prompt)
                decision = outer.replies[len(outer.prompts) - 1](prompt)
                if decision is None:
                    self.answer(400, {"error": "context too long"})
                    return
                message = {"role": "assistant", "content": json.dumps(decision)}
                self.answer(200, {"choices": [{"message": message, "finish_reason": "stop"}]})

            def answer(self, status: int, payload: dict[str, Any]) -> None:
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: Any) -> None:
                return

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.http.server_address[1]}/v1"


@pytest.fixture
def model_server() -> Iterator[ModelServer]:
    server = ModelServer()
    thread = threading.Thread(target=server.http.serve_forever, daemon=True)
    thread.start()
    yield server
    server.http.shutdown()
    server.http.server_close()
    thread.join()


def run_command(
    server: ModelServer, cwd: Path, *argv: str, model: str = "test-model"
) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("BROWSER_AGENT_")}
    env |= {
        "BROWSER_AGENT_LLM_BASE_URL": server.base_url,
        "BROWSER_AGENT_LLM_MODEL": model,
        "PYTHONIOENCODING": "utf-8",
    }
    return subprocess.run(
        [sys.executable, "-m", "browser_agent", "run", *argv],
        cwd=cwd,
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=90,
        check=False,
    )


def test_a_finished_run_prints_the_unverified_claim_and_writes_a_trace(
    model_server: ModelServer, demo_server: DemoServer, tmp_path: Path
) -> None:
    model_server.replies = [
        lambda prompt: {
            "kind": "act",
            "action": {
                "kind": "fill",
                "agent_id": element_in_prompt(prompt, "input", "Keywords"),
                "text": "Ryzen",
            },
            "reason": "search by processor",
            "plan": ["Search for Ryzen", "Report the matches"],
        },
        lambda prompt: {"kind": "finish", "answer": "typed the keyword", "data": {"count": 0}},
    ]
    url = demo_server.url("search.html")

    done = run_command(
        model_server, tmp_path, "Find Ryzen laptops", "--start-url", url, "--trace-dir", "out", "-v"
    )

    assert done.returncode == 0, done.stderr
    assert "Status: finished (the model reported the goal as achieved)" in done.stdout
    assert "Plan:   2 steps (made at step 1), last on 1" in done.stdout
    assert "  1. fill: search by processor" in done.stdout
    assert "Answer: typed the keyword" in done.stdout
    assert "Not verified: this is the model's claim" in done.stdout
    assert "INFO: step 1 (act fill)" in done.stderr
    assert "Goal: Find Ryzen laptops" in model_server.prompts[0]
    (folder,) = (tmp_path / "out").iterdir()
    assert f"Trace:  {folder}" in done.stdout
    trace = RunTrace.model_validate_json((folder / "run.json").read_text(encoding="utf-8"))
    assert trace.start_url == url
    assert trace.verdict is None


def test_a_missing_start_page_is_in_the_prompt_the_warnings_and_the_trace(
    model_server: ModelServer, demo_server: DemoServer, tmp_path: Path
) -> None:
    model_server.replies = [
        lambda prompt: {"kind": "ask_human", "reason": "the start page does not exist"}
    ]
    url = demo_server.url("no-such-page.html")

    done = run_command(
        model_server, tmp_path, "Find Ryzen laptops", "--start-url", url, "--trace-dir", "out"
    )

    (prompt,) = model_server.prompts
    assert "When the start page opened:\n- The server answered with HTTP error 404" in prompt
    assert "Warning: the start page answered with HTTP error 404" in done.stdout
    (folder,) = (tmp_path / "out").iterdir()
    trace = RunTrace.model_validate_json((folder / "run.json").read_text(encoding="utf-8"))
    assert len(trace.start_notes) == len(trace.warnings) == 1


def test_a_claim_that_fails_the_check_goes_back_to_the_model_until_it_holds(
    model_server: ModelServer, demo_server: DemoServer, tmp_path: Path
) -> None:
    model_server.replies = [
        lambda prompt: {"kind": "finish", "answer": "It is on the list"},
        lambda prompt: {
            "kind": "act",
            "action": {"kind": "click", "agent_id": element_in_prompt(prompt, "a", "Pico 12")},
            "reason": "open the product page",
        },
        lambda prompt: {"kind": "finish", "answer": "This is the Pico 12 page"},
    ]

    done = run_command(
        model_server,
        tmp_path,
        "Open the smallest laptop",
        "--start-url",
        demo_server.url("index.html"),
        "--expect-url",
        r"laptops/pico-\d+\.html$",
        "--expect-answer",
        "pico 12",
    )

    assert done.returncode == 0, done.stderr
    assert "  1. finish [failed: finish claim rejected by the goal check: 2 of 2" in done.stdout
    assert "Check:  met (all 2 criteria passed)" in done.stdout
    assert "Not verified" not in done.stdout
    assert "was rejected: the goal is not met yet" in model_server.prompts[1]
    for prompt in model_server.prompts:
        assert r"pico-\d+" not in prompt, "the expected values must not reach the model"


def test_a_finished_run_that_fails_the_check_exits_with_1(
    model_server: ModelServer, demo_server: DemoServer, tmp_path: Path
) -> None:
    model_server.replies = [lambda prompt: {"kind": "finish", "answer": "done"}] * 2

    done = run_command(
        model_server,
        tmp_path,
        "Find the flying laptop",
        "--start-url",
        demo_server.url("index.html"),
        "--expect-text",
        "flying laptop",
    )

    assert done.returncode == 1, done.stderr
    assert "Status: finished" in done.stdout
    assert "Check:  not_met (1 of 1 criteria failed: page shows 'flying laptop')" in done.stdout
    assert len(model_server.prompts) == 2, "one retry by default"


def test_a_login_page_at_the_start_needs_a_human_and_never_asks_the_model(
    model_server: ModelServer, demo_server: DemoServer, tmp_path: Path
) -> None:
    url = demo_server.url("account.html")

    done = run_command(model_server, tmp_path, "Show my orders", "--start-url", url)

    assert done.returncode == 1, done.stderr
    assert "Status: needs_human (a login form (visible password field) is shown on" in done.stdout
    assert url in done.stdout
    assert "Not verified" not in done.stdout
    assert model_server.prompts == []
    assert list(tmp_path.iterdir()) == []


def test_a_login_panel_opened_by_the_model_needs_a_human(
    model_server: ModelServer, demo_server: DemoServer, tmp_path: Path
) -> None:
    model_server.replies = [
        lambda prompt: {
            "kind": "act",
            "action": {
                "kind": "click",
                "agent_id": element_in_prompt(prompt, "button", "Sign in to see your orders"),
            },
            "reason": "open the orders",
        }
    ]

    done = run_command(
        model_server, tmp_path, "Show my orders", "--start-url", demo_server.url("orders.html")
    )

    assert done.returncode == 1, done.stderr
    assert "Status: needs_human" in done.stdout
    assert "a human must sign in" in done.stdout
    assert len(model_server.prompts) == 1


def test_a_provider_error_during_the_run_is_reported_without_a_traceback(
    model_server: ModelServer, demo_server: DemoServer, tmp_path: Path
) -> None:
    model_server.replies = [lambda prompt: None]

    done = run_command(
        model_server, tmp_path, "Look around", "--start-url", demo_server.url("index.html")
    )

    assert done.returncode == 1
    assert "Status: model_error" in done.stdout
    assert "HTTP 400" in done.stdout
    assert "Traceback" not in done.stderr


def test_a_model_the_server_does_not_list_is_refused_before_the_run(
    model_server: ModelServer, demo_server: DemoServer, tmp_path: Path
) -> None:
    url = demo_server.url("index.html")

    done = run_command(model_server, tmp_path, "Look around", "--start-url", url, model="other")

    assert done.returncode == 2
    assert done.stdout == ""
    assert "model 'other' is not listed" in done.stderr


def test_ctrl_c_ends_the_command_with_130_and_a_trace(
    model_server: ModelServer,
    demo_server: DemoServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # In this process, because Windows cannot send Ctrl+C to one child process only.
    def press_ctrl_c(prompt: str) -> dict[str, Any]:
        signal.raise_signal(signal.SIGINT)
        return {"kind": "finish", "answer": "too late"}

    model_server.replies = [press_ctrl_c]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BROWSER_AGENT_LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("BROWSER_AGENT_LLM_MODEL", "test-model")

    code = main(
        ["run", "Find laptops", "--start-url", demo_server.url("search.html"), "--trace-dir", "out"]
    )

    assert code == EXIT_INTERRUPTED == 130
    assert "interrupted: the run was stopped before it ended" in capsys.readouterr().err
    (folder,) = (tmp_path / "out").iterdir()
    assert f"run interrupted while deciding step 1; trace: {folder}" in caplog.text
    trace = RunTrace.model_validate_json((folder / "run.json").read_text(encoding="utf-8"))
    assert trace.status == "interrupted"


_ONE_TIME_CODE_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Confirm sign-in</title></head>
<body><main>
  <h1>Confirm your sign-in</h1>
  <label for="otp">Sign-in code</label>
  <input id="otp" autocomplete="one-time-code">
  <button type="button">Confirm</button>
</main></body></html>
"""


class _QuietFiles(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


@pytest.fixture
def one_time_code_page(tmp_path: Path) -> Iterator[str]:
    """URL of a page with a one-time-code field and no password field (so no login wall)."""
    site = tmp_path / "site"
    site.mkdir()
    (site / "confirm.html").write_text(_ONE_TIME_CODE_PAGE, encoding="utf-8")
    http = ThreadingHTTPServer(("127.0.0.1", 0), partial(_QuietFiles, directory=str(site)))
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{http.server_address[1]}/confirm.html"
    http.shutdown()
    http.server_close()
    thread.join()


def test_a_refused_sensitive_fill_never_reaches_the_output_or_the_trace(
    model_server: ModelServer, one_time_code_page: str, tmp_path: Path
) -> None:
    secret = "493817"
    model_server.replies = [
        lambda prompt: {
            "kind": "act",
            "action": {
                "kind": "fill",
                "agent_id": element_in_prompt(prompt, "input", "Sign-in code"),
                "text": secret,
            },
            "reason": "enter the code",
        }
    ]
    work = tmp_path / "work"
    work.mkdir()

    done = run_command(
        model_server,
        work,
        "Confirm my sign-in",
        "--start-url",
        one_time_code_page,
        "--trace-dir",
        "out",
        "-v",
    )

    assert done.returncode == 1, done.stderr
    assert "Status: needs_human" in done.stdout
    assert "1. fill: enter the code [failed:" in done.stdout
    assert secret not in done.stdout
    assert secret not in done.stderr
    (folder,) = (work / "out").iterdir()
    assert secret not in (folder / "run.json").read_text(encoding="utf-8")
