# ADR 0006: OpenAI-compatible decision provider

- Status: accepted
- Date: 2026-12-10

## Context

The loop, verification and traces run end to end with `ScriptedDecisionModel` only. The first
real provider should reach the most servers with the least code: local Ollama is the target for
real runs (no key), and hosted APIs should work too. Neither a model server nor an API key is
available where this is built, so the provider must be fully testable without the network.

## Decisions

### 1. One chat-completions request per decision, over plain httpx

`OpenAICompatDecisionModel` posts to `<base_url>/chat/completions` with `SYSTEM_PROMPT` as the
system message and `render_context(ctx)` as the user message, `stream: false`. No vendor SDK:
the request is a small JSON body, httpx is async, and `httpx.MockTransport` makes every path
testable in-process. The context is text only; screenshots are not sent, because the observation
already carries the page text and every interactive element with its id.

### 2. `response_format` is configurable, `json_schema` by default

`BROWSER_AGENT_LLM_RESPONSE_FORMAT`:

- `json_schema` (default): `{"type": "json_schema", "json_schema": {"name": "decision", "schema":
  decision_json_schema()}}`. Ollama and vLLM turn this into constrained decoding. `strict` is
  not set, because the decision schema (a `oneOf` with optional fields) is outside what OpenAI's
  strict mode accepts.
- `json_object`: any JSON object; the schema is appended to the system prompt so the model
  still sees the action fields.
- `none`: no `response_format` (servers that reject it); schema in the system prompt as above.

There is no automatic fallback between modes: a 400 is a configuration problem the user should
see, not something to retry with weaker guarantees.

### 3. Malformed answers reuse `InvalidDecisionError`; provider failures are a new typed family

The reply content is unwrapped from the first Markdown code fence if present (models often add
one even when asked for JSON), decoded, and passed to `parse_decision`. Empty content, invalid
JSON and schema-invalid decisions all raise `InvalidDecisionError` (ADR 0003): the loop records a
failed step, shows the error to the model and continues. A token-limit cut-off is named in the
error.

Everything else is a `DecisionProviderError` (in `browser_agent.errors`), which the loop turns
into `model_error`:

- `ProviderHTTPError` (status code, body excerpt, attempts, `retryable`),
- `ProviderUnavailableError` (refused connection, DNS, timeout),
- `ProviderResponseError` (2xx that is not a chat-completions response),
- `ProviderConfigError` (no model name, bad base URL, model not listed by the server).

### 4. Bounded retries for transient failures only

429, 5xx and httpx transport errors (including timeouts) are retried up to
`BROWSER_AGENT_LLM_MAX_RETRIES` times (default 2), waiting `1 s, 2 s, 4 s...` or the server's
numeric `Retry-After`, capped at 30 s. Other 4xx are raised at once: a bad request, a wrong key
or an unknown model does not get better by asking again. The sleep function is injectable so
tests run without waiting. Cancellation is not caught: `asyncio.CancelledError` propagates out of
a request or a backoff sleep.

### 5. The key is a secret end to end

`BROWSER_AGENT_LLM_API_KEY` is a `SecretStr` (empty means unset). The provider sends it only as
`Authorization: Bearer ...`, never logs request headers, masks it in `repr`, and replaces it in
error-body excerpts should a server echo it back.

### 6. The demo checks the server before starting a browser

`python -m browser_agent.demo --model openai_compat` builds the provider from `LLMSettings` and
calls `GET <base_url>/models` once. An unreachable server, a refused key, or a model list without
the configured model (Ollama's `:latest` suffix is accepted) prints one clear message and exits
with code 2. A server without a model list passes. `--model scripted` stays the default, so the
demo needs no server.

## Consequences

- One provider instance serves every scenario of a demo run; its HTTP client is closed with
  `async with` / `aclose()`.
- The provider is tested only against `httpx.MockTransport`, including a headless-Chromium
  scenario driven by scripted chat-completion replies. No live model run has been made yet, so
  prompt quality and the behaviour of real servers with this schema are unverified.
- Model names are not validated beyond the optional `/models` check; a server that lists models
  under different names than it accepts would need the check skipped (not configurable yet).
