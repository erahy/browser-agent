"""A :class:`DecisionModel` backed by an OpenAI-compatible ``/chat/completions`` endpoint.

One decision is one request: :data:`SYSTEM_PROMPT` as the system message, :func:`render_context`
as the user message (text only, no screenshots), and a ``response_format`` asking for JSON that
matches :func:`decision_json_schema`. The reply's content is unwrapped from a Markdown code fence
if there is one, decoded and validated with :func:`parse_decision`.

Errors follow the :class:`DecisionModel` contract:

- an answer that is not JSON or not a valid decision raises :class:`InvalidDecisionError`, which
  the agent loop records as a failed step and shows to the model on the next turn;
- 429, 5xx and transport errors (refused connection, timeout) are retried with exponential
  backoff, up to ``max_retries`` times, then raise :class:`ProviderHTTPError` or
  :class:`ProviderUnavailableError`; other HTTP errors (400, 401, 404...) raise
  :class:`ProviderHTTPError` at once. The loop ends the run with ``model_error`` on these.

The API key, when there is one, is sent only as the ``Authorization`` header. It is kept as a
``SecretStr``, never logged, and masked in ``repr`` and in error details.

Local Ollama (``http://localhost:11434/v1``, no key) is the intended server for real runs; any
server that implements OpenAI's chat-completions API should work.
"""

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from types import TracebackType
from typing import Any, Self

import httpx
from pydantic import JsonValue, SecretStr

from browser_agent.config import LLMSettings, ResponseFormatMode
from browser_agent.decision.models import (
    Decision,
    DecisionContext,
    InvalidDecisionError,
    decision_json_schema,
    parse_decision,
)
from browser_agent.decision.prompt import SYSTEM_PROMPT, render_context
from browser_agent.errors import (
    ProviderConfigError,
    ProviderHTTPError,
    ProviderResponseError,
    ProviderUnavailableError,
)

logger = logging.getLogger(__name__)

type Sleep = Callable[[float], Awaitable[None]]

DEFAULT_BACKOFF_S = 1.0
MAX_BACKOFF_S = 30.0
DETAIL_CHARS = 300
SCHEMA_NAME = "decision"

_FENCE = re.compile(r"```[ \t]*(?:json)?[ \t]*\r?\n?(.*?)```", re.DOTALL | re.IGNORECASE)


def strip_code_fence(text: str) -> str:
    """The JSON inside the first Markdown code fence of ``text``, or ``text`` stripped."""
    match = _FENCE.search(text)
    return (match.group(1) if match else text).strip()


def response_format_for(mode: ResponseFormatMode) -> dict[str, JsonValue] | None:
    """The ``response_format`` request field for ``mode``; None means "do not send one"."""
    if mode == "json_schema":
        # Not "strict": the decision schema (a oneOf with optional fields) is outside what
        # OpenAI's strict mode accepts. Servers that enforce schemas (Ollama, vLLM) still do.
        return {
            "type": "json_schema",
            "json_schema": {"name": SCHEMA_NAME, "schema": decision_json_schema()},
        }
    if mode == "json_object":
        return {"type": "json_object"}
    return None


def system_prompt_for(mode: ResponseFormatMode) -> str:
    """The system message. Without a schema in ``response_format``, the schema goes in here."""
    if mode == "json_schema":
        return SYSTEM_PROMPT
    schema = json.dumps(decision_json_schema(), separators=(",", ":"))
    return f"{SYSTEM_PROMPT}\nThe decision must match this JSON schema:\n{schema}\n"


def _retryable(status_code: int) -> bool:
    return status_code == 429 or status_code >= 500


class OpenAICompatDecisionModel:
    """Asks an OpenAI-compatible chat-completions server for each decision.

    Use it as an async context manager, or call :meth:`aclose`, to close its HTTP client.
    ``transport`` and ``sleep`` exist for tests (``httpx.MockTransport``, a fake backoff).
    """

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: SecretStr | str | None = None,
        timeout_s: float = 120.0,
        max_retries: int = 2,
        temperature: float = 0.0,
        response_format: ResponseFormatMode = "json_schema",
        backoff_s: float = DEFAULT_BACKOFF_S,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        if not model.strip():
            raise ProviderConfigError("model name must not be empty")
        if not re.match(r"^https?://\S+$", base_url):
            raise ProviderConfigError(f"base URL must start with http:// or https://: {base_url}")
        if max_retries < 0:
            raise ProviderConfigError("max_retries must be 0 or more")
        if timeout_s <= 0:
            raise ProviderConfigError("timeout_s must be more than 0")
        key = SecretStr(api_key) if isinstance(api_key, str) else api_key
        self._api_key = key if key is not None and key.get_secret_value() else None
        self._base_url = base_url.rstrip("/")
        self._model = model.strip()
        self._max_retries = max_retries
        self._temperature = temperature
        self._response_format = response_format
        self._backoff_s = backoff_s
        self._sleep = sleep
        headers = {"Accept": "application/json"}
        if self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key.get_secret_value()}"
        self._client = httpx.AsyncClient(
            headers=headers, timeout=httpx.Timeout(timeout_s), transport=transport
        )

    @classmethod
    def from_settings(
        cls,
        settings: LLMSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> Self:
        """Build from ``BROWSER_AGENT_LLM_*`` settings.

        Raises:
            ProviderConfigError: no model name is configured.
        """
        if settings.model is None:
            raise ProviderConfigError(
                "no model configured: set BROWSER_AGENT_LLM_MODEL "
                "(for Ollama, a model you have pulled, e.g. the name shown by `ollama list`)"
            )
        return cls(
            base_url=settings.base_url,
            model=settings.model,
            api_key=settings.api_key,
            timeout_s=settings.timeout_s,
            max_retries=settings.max_retries,
            temperature=settings.temperature,
            response_format=settings.response_format,
            transport=transport,
            sleep=sleep,
        )

    @property
    def name(self) -> str:
        return f"openai_compat:{self._model}"

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def chat_url(self) -> str:
        return f"{self._base_url}/chat/completions"

    def __repr__(self) -> str:
        key = None if self._api_key is None else "**********"
        return (
            f"{type(self).__name__}(base_url={self._base_url!r}, model={self._model!r}, "
            f"api_key={key!r}, response_format={self._response_format!r})"
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    def request_body(self, context: DecisionContext) -> dict[str, JsonValue]:
        """The JSON body sent for ``context``."""
        body: dict[str, JsonValue] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt_for(self._response_format)},
                {"role": "user", "content": render_context(context)},
            ],
            "temperature": self._temperature,
            "stream": False,
        }
        response_format = response_format_for(self._response_format)
        if response_format is not None:
            body["response_format"] = response_format
        return body

    async def decide(self, context: DecisionContext) -> Decision:
        """Ask the server for one decision.

        Raises:
            InvalidDecisionError: the answer is not JSON or not a valid decision.
            ProviderHTTPError: an HTTP error status (after retries for 429 and 5xx).
            ProviderUnavailableError: the server could not be reached, after retries.
            ProviderResponseError: a 2xx answer that is not a chat-completions response.
        """
        response = await self._post(self.request_body(context))
        content, finish_reason = self._reply(response)
        return self._decision(content, finish_reason)

    async def check_server(self) -> None:
        """One quick request to ``<base_url>/models``, to fail early with a clear error.

        A server without a model list (any status other than 401/403) passes. When the list
        exists and does not name the configured model, that is reported.

        Raises:
            ProviderUnavailableError: the server could not be reached.
            ProviderHTTPError: the server refused the credentials (401/403).
            ProviderConfigError: the server lists its models and the configured one is not there.
        """
        url = f"{self._base_url}/models"
        try:
            response = await self._client.get(url)
        except httpx.TransportError as error:
            raise ProviderUnavailableError(url, _describe(error), attempts=1) from error
        if response.status_code in (401, 403):
            raise ProviderHTTPError(url, response.status_code, self._detail(response), attempts=1)
        if not response.is_success:
            return
        listed = _model_ids(response)
        if listed is None or not listed:
            return
        if self._model not in listed and f"{self._model}:latest" not in listed:
            shown = ", ".join(sorted(listed)[:20])
            raise ProviderConfigError(
                f"model {self._model!r} is not listed by {url} (listed: {shown}); "
                "check BROWSER_AGENT_LLM_MODEL (for Ollama: `ollama pull <model>`)"
            )

    async def _post(self, body: dict[str, JsonValue]) -> httpx.Response:
        url = self.chat_url
        attempts = self._max_retries + 1
        for attempt in range(1, attempts + 1):
            retry_after: str | None = None
            try:
                response = await self._client.post(url, json=body)
            except httpx.TransportError as error:
                failure = _describe(error)
                if attempt == attempts:
                    raise ProviderUnavailableError(url, failure, attempts=attempt) from error
            else:
                if response.is_success:
                    return response
                if not _retryable(response.status_code) or attempt == attempts:
                    raise ProviderHTTPError(
                        url, response.status_code, self._detail(response), attempts=attempt
                    )
                failure = f"HTTP {response.status_code}"
                retry_after = response.headers.get("retry-after")
            delay = self._delay(attempt, retry_after)
            logger.warning(
                "%s: attempt %d of %d failed (%s); retrying in %.1f s",
                self.name,
                attempt,
                attempts,
                failure,
                delay,
            )
            await self._sleep(delay)
        raise AssertionError("unreachable: the last attempt returns or raises")

    def _delay(self, attempt: int, retry_after: str | None) -> float:
        """Exponential backoff, or the server's ``Retry-After`` seconds; both capped."""
        delay: float = self._backoff_s * 2.0 ** (attempt - 1)
        if retry_after is not None:
            # An HTTP date instead of seconds keeps the computed backoff.
            with contextlib.suppress(ValueError):
                delay = max(float(retry_after), 0.0)
        return min(delay, MAX_BACKOFF_S)

    def _detail(self, response: httpx.Response) -> str:
        """The start of an error body, with the API key masked should a server echo it."""
        text = " ".join(response.text.split())[:DETAIL_CHARS] or "(empty body)"
        if self._api_key is not None:
            text = text.replace(self._api_key.get_secret_value(), "**********")
        return text

    def _reply(self, response: httpx.Response) -> tuple[str | None, str | None]:
        """The first choice's message content and finish reason."""
        try:
            payload: Any = response.json()
        except ValueError as error:
            raise ProviderResponseError(
                f"{self.chat_url} answered HTTP {response.status_code} without JSON: "
                f"{self._detail(response)}"
            ) from error
        try:
            choice = payload["choices"][0]
            message = choice["message"]
            content = message.get("content")
        except (KeyError, IndexError, TypeError, AttributeError) as error:
            raise ProviderResponseError(
                f"{self.chat_url} answered without choices[0].message: {self._detail(response)}"
            ) from error
        finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None
        return (
            content if isinstance(content, str) else None,
            finish_reason if isinstance(finish_reason, str) else None,
        )

    def _decision(self, content: str | None, finish_reason: str | None) -> Decision:
        cut = " (the reply was cut off at the token limit)" if finish_reason == "length" else ""
        if content is None or not content.strip():
            raise InvalidDecisionError(content, (f"<root>: the model returned no content{cut}",))
        text = strip_code_fence(content)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            raise InvalidDecisionError(
                content,
                (
                    f"<root>: not valid JSON ({error.msg} at line {error.lineno} "
                    f"column {error.colno}){cut}",
                ),
            ) from error
        return parse_decision(data)


def _describe(error: httpx.TransportError) -> str:
    return f"{type(error).__name__}: {error}" if str(error) else type(error).__name__


def _model_ids(response: httpx.Response) -> set[str] | None:
    """Model ids from an OpenAI-style ``{"data": [{"id": ...}]}`` list, or None."""
    try:
        payload: Any = response.json()
        return {str(item["id"]) for item in payload["data"]}
    except (ValueError, KeyError, TypeError):
        return None
