"""The agent loop driven by OpenAICompatDecisionModel over httpx.MockTransport.

Real headless Chromium and the local demo site; the "model server" is a function that reads the
rendered prompt the provider sent and replies with scripted chat completions. No network and no
language model: this tests the wiring (prompt in, decision out, errors handled), not model quality.
"""

import json
import re
from typing import Any

import httpx
import pytest

from browser_agent.agent import AgentRun, BrowserAgent
from browser_agent.browser import BrowserSession
from browser_agent.config import BrowserSettings
from browser_agent.decision import OpenAICompatDecisionModel
from browser_agent.demo_server import DemoServer
from browser_agent.scenarios import SEARCH_BY_PROCESSOR

pytestmark = pytest.mark.browser


def completion(content: str) -> httpx.Response:
    message = {"role": "assistant", "content": content}
    return httpx.Response(200, json={"choices": [{"message": message, "finish_reason": "stop"}]})


def element_in_prompt(prompt: str, tag: str, name: str) -> str:
    """The id the prompt lists for the element, the way a model would read it."""
    match = re.search(rf"^\[(e\d+)\] {tag}\b[^\n]*\"{re.escape(name)}\"", prompt, re.MULTILINE)
    assert match is not None, f"no {tag} {name!r} in the prompt"
    return match.group(1)


class ScriptedServer:
    """Answers each chat-completions request with the next scripted reply."""

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.statuses: list[int] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body: Any = json.loads(request.content)
        assert body["response_format"]["type"] == "json_schema"
        prompt: str = body["messages"][1]["content"]
        self.prompts.append(prompt)
        response = self.reply(len(self.prompts), prompt)
        self.statuses.append(response.status_code)
        return response

    def reply(self, call: int, prompt: str) -> httpx.Response:
        if call == 1:
            keywords = element_in_prompt(prompt, "input", "Keywords")
            act = {
                "kind": "act",
                "action": {"kind": "fill", "agent_id": keywords, "text": "Ryzen"},
                "reason": "search by processor",
            }
            return completion(f"```json\n{json.dumps(act)}\n```")
        if call == 2:
            return httpx.Response(429, text="rate limited")
        if call == 3:
            search = element_in_prompt(prompt, "button", "Search")
            act = {
                "kind": "act",
                "action": {"kind": "submit", "agent_id": search},
                "reason": "run the search",
            }
            return completion(json.dumps(act))
        if call == 4:
            return completion("I think the answer is two laptops.")
        assert "failed: invalid decision" in prompt  # the bad answer was shown to the model
        models = [name for name in ("Lumen 13", "Lumen 15 Studio") if f'"{name}"' in prompt]
        finish = {
            "kind": "finish",
            "answer": f"2 matching laptops: {', '.join(models)}",
            "data": {"count": 2, "models": models},
        }
        return completion(json.dumps(finish))


async def no_sleep(delay: float) -> None:
    return None


async def run_search(
    settings: BrowserSettings, demo_server: DemoServer, model: OpenAICompatDecisionModel
) -> AgentRun:
    async with model, BrowserSession(settings) as session:
        return await BrowserAgent(session, model).run(
            SEARCH_BY_PROCESSOR.goal,
            start_url=demo_server.url(SEARCH_BY_PROCESSOR.start_path),
            check=SEARCH_BY_PROCESSOR.check,
        )


async def test_provider_drives_a_demo_scenario_to_a_met_goal(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    server = ScriptedServer()
    model = OpenAICompatDecisionModel(
        base_url="http://llm.test/v1",
        model="scripted-replies",
        transport=httpx.MockTransport(server),
        sleep=no_sleep,
    )

    run = await run_search(settings, demo_server, model)

    assert run.status == "finished", run.reason
    assert run.verdict is not None
    assert run.verdict.status == "met", run.verdict.reason
    assert run.data == {"count": 2, "models": ["Lumen 13", "Lumen 15 Studio"]}
    assert server.statuses == [200, 429, 200, 200, 200]
    assert [step.failed for step in run.steps] == [False, False, True, False]
    assert run.steps[2].error is not None
    assert "not valid JSON" in run.steps[2].error


async def test_a_server_that_keeps_failing_ends_the_run_with_model_error(
    settings: BrowserSettings, demo_server: DemoServer
) -> None:
    calls: list[httpx.Request] = []

    def failing(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(503, text="model is loading")

    model = OpenAICompatDecisionModel(
        base_url="http://llm.test/v1",
        model="down",
        max_retries=1,
        transport=httpx.MockTransport(failing),
        sleep=no_sleep,
    )

    run = await run_search(settings, demo_server, model)

    assert run.status == "model_error"
    assert "ProviderHTTPError" in run.reason
    assert "HTTP 503 after 2 attempts" in run.reason
    assert run.steps == ()
    assert len(calls) == 2
