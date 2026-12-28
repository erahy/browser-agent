from pathlib import Path
from typing import Literal

from playwright.async_api import ViewportSize
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class BrowserSettings(BaseSettings):
    """Browser runtime settings, read from ``BROWSER_AGENT_*`` environment variables or ``.env``."""

    model_config = SettingsConfigDict(
        env_prefix="BROWSER_AGENT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
        validate_default=True,
    )

    headless: bool = True
    viewport_width: int = Field(default=1280, ge=320, le=7680)
    viewport_height: int = Field(default=800, ge=240, le=4320)
    navigation_timeout_ms: int = Field(default=15_000, gt=0, le=300_000)
    action_timeout_ms: int = Field(default=5_000, gt=0, le=120_000)
    max_wait_ms: int = Field(
        default=5_000,
        gt=0,
        le=60_000,
        description="Longest time one wait action may take; longer requests are cut to this.",
    )
    artifacts_dir: Path = Path("artifacts")
    max_steps: int = Field(default=25, ge=1, le=500, description="Decisions allowed per run.")
    max_consecutive_failures: int = Field(
        default=3,
        ge=1,
        le=50,
        description="Failed steps in a row (invalid answer, refused action, browser error) "
        "after which a run stops.",
    )
    max_repeated_steps: int = Field(
        default=3,
        ge=0,
        le=50,
        description="Steps in a row that repeat an earlier action on an unchanged page, after "
        "which a run stops; 0 never stops a run for this.",
    )
    max_goal_retries: int = Field(
        default=1,
        ge=0,
        le=10,
        description="Finish claims per run that may fail the goal check (not_met) and be sent "
        "back to the model to keep working; 0 ends the run on the first claim.",
    )

    @property
    def viewport(self) -> ViewportSize:
        return {"width": self.viewport_width, "height": self.viewport_height}


ResponseFormatMode = Literal["json_schema", "json_object", "none"]
"""How a chat-completions request asks for JSON: ``json_schema`` sends the decision schema in
``response_format``, ``json_object`` asks for any JSON object, ``none`` sends no
``response_format`` and relies on the prompt."""


class LLMSettings(BaseSettings):
    """OpenAI-compatible model server settings, read from ``BROWSER_AGENT_LLM_*`` or ``.env``.

    The defaults point at a local Ollama server, which needs no API key. ``api_key`` is a
    ``SecretStr``: it is masked in ``repr`` and only ever sent as the ``Authorization`` header.
    Empty variables count as unset, so ``BROWSER_AGENT_LLM_API_KEY=`` means "no key".
    """

    model_config = SettingsConfigDict(
        env_prefix="BROWSER_AGENT_LLM_",
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        frozen=True,
        validate_default=True,
    )

    base_url: str = Field(
        default="http://localhost:11434/v1",
        pattern=r"^https?://\S+$",
        description="API root; requests go to <base_url>/chat/completions.",
    )
    model: str | None = Field(
        default=None, min_length=1, description="Model name as the server knows it."
    )
    api_key: SecretStr | None = None
    timeout_s: float = Field(default=120.0, gt=0, le=600, description="Per HTTP request.")
    max_retries: int = Field(
        default=2, ge=0, le=10, description="Retries after a 429, a 5xx or a transport error."
    )
    temperature: float = Field(default=0.0, ge=0, le=2)
    response_format: ResponseFormatMode = "json_schema"
