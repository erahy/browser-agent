"""OpenAICompatDecisionModel against httpx.MockTransport: no network, no model server."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from browser_agent import demo
from browser_agent.actions import FillAction
from browser_agent.config import LLMSettings
from browser_agent.decision import (
    SYSTEM_PROMPT,
    ActDecision,
    AskHumanDecision,
    DecisionContext,
    FinishDecision,
    InvalidDecisionError,
    OpenAICompatDecisionModel,
    decision_json_schema,
    render_context,
    strip_code_fence,
)
from browser_agent.demo_server import DemoServer
from browser_agent.errors import (
    DecisionProviderError,
    ProviderConfigError,
    ProviderHTTPError,
    ProviderResponseError,
    ProviderUnavailableError,
)
from browser_agent.observation import InteractiveElement, PageObservation, PageSignals

BASE_URL = "http://llm.test/v1"
CHAT_URL = f"{BASE_URL}/chat/completions"
SECRET = "sk-test-not-a-real-key-123"

type Handler = Callable[[httpx.Request], httpx.Response]

LLM_ENV = (
    "BASE_URL",
    "MODEL",
    "API_KEY",
    "TIMEOUT_S",
    "MAX_RETRIES",
    "TEMPERATURE",
    "RESPONSE_FORMAT",
)


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    for name in LLM_ENV:
        monkeypatch.delenv(f"BROWSER_AGENT_LLM_{name}", raising=False)


def make_context() -> DecisionContext:
    keywords = InteractiveElement(
        agent_id="e4",
        tag="input",
        role="searchbox",
        name="Keywords",
        label="Keywords",
        placeholder=None,
        input_type="search",
        href=None,
        value="",
        value_masked=False,
        checked=None,
        visible=True,
        in_viewport=True,
        enabled=True,
    )
    observation = PageObservation(
        document_id="doc-1",
        url="http://127.0.0.1:8765/search.html",
        title="Search",
        text="Search laptops 6 results",
        text_truncated=False,
        elements=(keywords,),
        interactive_total=1,
        interactive_visible=1,
        elements_truncated=False,
        signals=PageSignals(has_password_field=False, likely_captcha=False, captcha_markers=()),
    )
    return DecisionContext(goal="Find Ryzen laptops", observation=observation, step=1, max_steps=5)


def completion(content: str | None, *, finish_reason: str = "stop") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": finish_reason,
                }
            ],
        },
    )


class Recorder:
    """A MockTransport handler that replays responses and keeps every request."""

    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def body(self, index: int = 0) -> Any:
        return json.loads(self.requests[index].content)


class FakeSleep:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def provider(
    handler: Handler, *, sleep: FakeSleep | None = None, **overrides: Any
) -> OpenAICompatDecisionModel:
    options: dict[str, Any] = {"base_url": BASE_URL, "model": "test-model", "max_retries": 2}
    options.update(overrides)
    return OpenAICompatDecisionModel(
        transport=httpx.MockTransport(handler), sleep=sleep or FakeSleep(), **options
    )


async def decide(model: OpenAICompatDecisionModel) -> Any:
    async with model:
        return await model.decide(make_context())


class TestDecisions:
    async def test_act(self) -> None:
        answer = {
            "kind": "act",
            "action": {"kind": "fill", "agent_id": "e4", "text": "Ryzen"},
            "reason": "type the keyword",
        }
        decision = await decide(provider(Recorder(completion(json.dumps(answer)))))
        assert isinstance(decision, ActDecision)
        assert decision.action == FillAction(agent_id="e4", text="Ryzen")

    async def test_finish(self) -> None:
        answer = {"kind": "finish", "answer": "2 laptops", "data": {"count": 2}}
        decision = await decide(provider(Recorder(completion(json.dumps(answer)))))
        assert decision == FinishDecision(answer="2 laptops", data={"count": 2})

    async def test_ask_human(self) -> None:
        answer = {"kind": "ask_human", "reason": "the page asks for a password"}
        decision = await decide(provider(Recorder(completion(json.dumps(answer)))))
        assert decision == AskHumanDecision(reason="the page asks for a password")

    @pytest.mark.parametrize(
        "content",
        [
            '```json\n{"kind": "ask_human", "reason": "login"}\n```',
            '```\n{"kind": "ask_human", "reason": "login"}\n```',
            'Here is my decision:\n```JSON\n{"kind": "ask_human", "reason": "login"}\n```\n',
        ],
    )
    async def test_fenced_json(self, content: str) -> None:
        decision = await decide(provider(Recorder(completion(content))))
        assert decision == AskHumanDecision(reason="login")


class TestInvalidAnswers:
    async def test_invalid_json_is_an_invalid_decision(self) -> None:
        with pytest.raises(InvalidDecisionError, match="not valid JSON") as caught:
            await decide(provider(Recorder(completion('{"kind": "act", '))))
        assert caught.value.raw == '{"kind": "act", '

    async def test_schema_invalid_decision(self) -> None:
        content = json.dumps({"kind": "act", "action": {"kind": "teleport"}, "reason": "x"})
        with pytest.raises(InvalidDecisionError, match=r"action"):
            await decide(provider(Recorder(completion(content))))

    async def test_empty_content_mentions_the_token_limit(self) -> None:
        with pytest.raises(InvalidDecisionError, match=r"no content.*token limit"):
            await decide(provider(Recorder(completion(None, finish_reason="length"))))

    async def test_a_reply_without_choices_is_a_provider_error(self) -> None:
        model = provider(Recorder(httpx.Response(200, json={"error": "nope"})))
        with pytest.raises(ProviderResponseError):
            await decide(model)

    async def test_a_reply_that_is_not_json_is_a_provider_error(self) -> None:
        model = provider(Recorder(httpx.Response(200, text="<html>proxy</html>")))
        with pytest.raises(ProviderResponseError, match="without JSON"):
            await decide(model)


class TestRetries:
    async def test_429_then_success(self) -> None:
        recorder = Recorder(
            httpx.Response(429, text="slow down"),
            completion('{"kind": "ask_human", "reason": "login"}'),
        )
        sleep = FakeSleep()
        decision = await decide(provider(recorder, sleep=sleep, backoff_s=0.5))
        assert decision == AskHumanDecision(reason="login")
        assert len(recorder.requests) == 2
        assert sleep.delays == [0.5]

    async def test_retry_after_seconds_are_respected_and_capped(self) -> None:
        recorder = Recorder(
            httpx.Response(429, headers={"Retry-After": "3"}),
            httpx.Response(503, headers={"Retry-After": "9999"}),
            completion('{"kind": "ask_human", "reason": "login"}'),
        )
        sleep = FakeSleep()
        await decide(provider(recorder, sleep=sleep))
        assert sleep.delays == [3.0, 30.0]

    async def test_5xx_exhausted(self) -> None:
        recorder = Recorder(*(httpx.Response(502, text="bad gateway") for _ in range(3)))
        sleep = FakeSleep()
        with pytest.raises(ProviderHTTPError, match="HTTP 502 after 3 attempts") as caught:
            await decide(provider(recorder, sleep=sleep, backoff_s=1.0))
        assert caught.value.status_code == 502
        assert caught.value.retryable
        assert len(recorder.requests) == 3
        assert sleep.delays == [1.0, 2.0]

    async def test_transport_errors_are_retried_then_raised(self) -> None:
        recorder = Recorder(*(httpx.ConnectError("connection refused") for _ in range(2)))
        with pytest.raises(ProviderUnavailableError, match=r"after 2 attempts.*ConnectError"):
            await decide(provider(recorder, max_retries=1))
        assert len(recorder.requests) == 2

    async def test_timeout_then_success(self) -> None:
        recorder = Recorder(
            httpx.ReadTimeout("read timed out"),
            completion('{"kind": "ask_human", "reason": "login"}'),
        )
        assert await decide(provider(recorder)) == AskHumanDecision(reason="login")

    @pytest.mark.parametrize("status", [400, 401, 404, 422])
    async def test_other_4xx_is_not_retried(self, status: int) -> None:
        recorder = Recorder(httpx.Response(status, json={"error": {"message": "bad request"}}))
        sleep = FakeSleep()
        with pytest.raises(ProviderHTTPError, match=f"HTTP {status}: .*bad request") as caught:
            await decide(provider(recorder, sleep=sleep))
        assert caught.value.status_code == status
        assert not caught.value.retryable
        assert len(recorder.requests) == 1
        assert sleep.delays == []

    async def test_cancellation_during_backoff_propagates(self) -> None:
        recorder = Recorder(httpx.Response(503), httpx.Response(503), httpx.Response(503))
        sleeping = asyncio.Event()

        async def sleep_forever(delay: float) -> None:
            sleeping.set()
            await asyncio.Event().wait()

        model = OpenAICompatDecisionModel(
            base_url=BASE_URL,
            model="test-model",
            transport=httpx.MockTransport(recorder),
            sleep=sleep_forever,
        )
        async with model:
            task = asyncio.create_task(model.decide(make_context()))
            await sleeping.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert len(recorder.requests) == 1

    async def test_provider_errors_are_decision_provider_errors(self) -> None:
        # The loop ends the run with model_error on these, and records InvalidDecisionError.
        assert issubclass(ProviderHTTPError, DecisionProviderError)
        assert issubclass(ProviderUnavailableError, DecisionProviderError)
        assert not issubclass(InvalidDecisionError, DecisionProviderError)


class TestRequest:
    async def test_body_has_prompt_context_and_response_format(self) -> None:
        recorder = Recorder(completion('{"kind": "ask_human", "reason": "login"}'))
        await decide(provider(recorder, temperature=0.2))

        request = recorder.requests[0]
        assert request.method == "POST"
        assert str(request.url) == CHAT_URL
        body = recorder.body()
        assert body["model"] == "test-model"
        assert body["temperature"] == 0.2
        assert body["stream"] is False
        assert body["messages"] == [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": render_context(make_context())},
        ]
        assert body["response_format"] == {
            "type": "json_schema",
            "json_schema": {"name": "decision", "schema": decision_json_schema()},
        }

    async def test_json_object_mode_puts_the_schema_in_the_system_prompt(self) -> None:
        recorder = Recorder(completion('{"kind": "ask_human", "reason": "login"}'))
        await decide(provider(recorder, response_format="json_object"))
        body = recorder.body()
        assert body["response_format"] == {"type": "json_object"}
        system = body["messages"][0]["content"]
        assert system.startswith(SYSTEM_PROMPT)
        assert '"ask_human"' in system.split("JSON schema:", 1)[1]

    async def test_none_mode_sends_no_response_format(self) -> None:
        recorder = Recorder(completion('{"kind": "ask_human", "reason": "login"}'))
        await decide(provider(recorder, response_format="none"))
        assert "response_format" not in recorder.body()

    async def test_no_auth_header_without_a_key(self) -> None:
        recorder = Recorder(completion('{"kind": "ask_human", "reason": "login"}'))
        await decide(provider(recorder))
        assert "authorization" not in recorder.requests[0].headers

    async def test_empty_key_counts_as_no_key(self) -> None:
        recorder = Recorder(completion('{"kind": "ask_human", "reason": "login"}'))
        await decide(provider(recorder, api_key=""))
        assert "authorization" not in recorder.requests[0].headers

    async def test_bearer_header_with_a_key(self) -> None:
        recorder = Recorder(completion('{"kind": "ask_human", "reason": "login"}'))
        await decide(provider(recorder, api_key=SecretStr(SECRET)))
        assert recorder.requests[0].headers["authorization"] == f"Bearer {SECRET}"

    async def test_key_is_not_leaked(self) -> None:
        body = {"error": {"message": f"Incorrect API key provided: {SECRET}"}}
        model = provider(Recorder(httpx.Response(401, json=body)), api_key=SECRET)
        assert SECRET not in repr(model)
        assert "**********" in repr(model)
        with pytest.raises(ProviderHTTPError) as caught:
            await decide(model)
        assert SECRET not in str(caught.value)
        settings = LLMSettings(model="m", api_key=SecretStr(SECRET))
        assert SECRET not in repr(settings)
        assert SECRET not in str(settings.model_dump())


class TestStripCodeFence:
    def test_plain_text_is_only_stripped(self) -> None:
        assert strip_code_fence('  {"a": 1}\n') == '{"a": 1}'

    def test_fence_without_newline(self) -> None:
        assert strip_code_fence('```json {"a": 1}```') == '{"a": 1}'


class TestSettings:
    def test_defaults_target_local_ollama(self) -> None:
        settings = LLMSettings()
        assert settings.base_url == "http://localhost:11434/v1"
        assert settings.model is None
        assert settings.api_key is None
        assert settings.response_format == "json_schema"
        assert settings.max_retries == 2

    def test_reads_prefixed_environment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("BROWSER_AGENT_LLM_BASE_URL", "https://api.example.test/v1")
        monkeypatch.setenv("BROWSER_AGENT_LLM_MODEL", "qwen2.5:7b")
        monkeypatch.setenv("BROWSER_AGENT_LLM_API_KEY", SECRET)
        monkeypatch.setenv("BROWSER_AGENT_LLM_MAX_RETRIES", "0")
        monkeypatch.setenv("BROWSER_AGENT_LLM_RESPONSE_FORMAT", "json_object")
        settings = LLMSettings()
        assert settings.base_url == "https://api.example.test/v1"
        assert settings.model == "qwen2.5:7b"
        assert settings.api_key is not None
        assert settings.api_key.get_secret_value() == SECRET
        assert settings.max_retries == 0
        assert settings.response_format == "json_object"

    def test_empty_variables_count_as_unset(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("BROWSER_AGENT_LLM_MODEL", "")
        monkeypatch.setenv("BROWSER_AGENT_LLM_API_KEY", "")
        settings = LLMSettings()
        assert settings.model is None
        assert settings.api_key is None

    def test_from_settings_needs_a_model(self) -> None:
        with pytest.raises(ProviderConfigError, match="BROWSER_AGENT_LLM_MODEL"):
            OpenAICompatDecisionModel.from_settings(LLMSettings())

    def test_from_settings(self) -> None:
        model = OpenAICompatDecisionModel.from_settings(
            LLMSettings(model="llama3.1", base_url="http://localhost:11434/v1/")
        )
        assert model.name == "openai_compat:llama3.1"
        assert model.chat_url == "http://localhost:11434/v1/chat/completions"


class TestCheckServer:
    async def test_unreachable(self) -> None:
        model = provider(Recorder(httpx.ConnectError("connection refused")))
        with pytest.raises(ProviderUnavailableError, match=r"/v1/models: ConnectError"):
            async with model:
                await model.check_server()

    async def test_listed_model_passes(self) -> None:
        listing = {"object": "list", "data": [{"id": "test-model:latest"}]}
        model = provider(Recorder(httpx.Response(200, json=listing)))
        async with model:
            await model.check_server()

    async def test_unlisted_model_is_reported(self) -> None:
        listing = {"object": "list", "data": [{"id": "other:latest"}]}
        model = provider(Recorder(httpx.Response(200, json=listing)))
        with pytest.raises(ProviderConfigError, match="not listed"):
            async with model:
                await model.check_server()

    async def test_server_without_a_model_list_passes(self) -> None:
        model = provider(Recorder(httpx.Response(404)))
        async with model:
            await model.check_server()

    async def test_refused_key(self) -> None:
        model = provider(Recorder(httpx.Response(401)))
        with pytest.raises(ProviderHTTPError, match="HTTP 401"):
            async with model:
                await model.check_server()


class TestDemoEntryPoint:
    def test_without_a_model_name_exits_2_with_a_message(
        self, demo_server: DemoServer, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert demo.main(["--model", "openai_compat", "--site", str(demo_server.root)]) == 2
        assert "BROWSER_AGENT_LLM_MODEL" in capsys.readouterr().err

    def test_unreachable_server_exits_2_before_any_browser_starts(
        self,
        demo_server: DemoServer,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        tmp_path: Path,
    ) -> None:
        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        unreachable = OpenAICompatDecisionModel(
            base_url="http://localhost:11434/v1",
            model="llama3.1",
            transport=httpx.MockTransport(refuse),
        )
        monkeypatch.setattr(
            OpenAICompatDecisionModel, "from_settings", classmethod(lambda cls, s: unreachable)
        )
        monkeypatch.setattr(demo, "BrowserSession", None)  # any browser use would fail loudly

        traces = tmp_path / "traces"
        exit_code = demo.main(
            [
                "--model",
                "openai_compat",
                "--trace-dir",
                str(traces),
                "--site",
                str(demo_server.root),
            ]
        )

        captured = capsys.readouterr()
        assert exit_code == 2
        assert "could not reach http://localhost:11434/v1/models" in captured.err
        assert "ollama serve" in captured.err
        assert "Traceback" not in captured.err
        assert not traces.exists()
