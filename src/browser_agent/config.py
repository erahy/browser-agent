from pathlib import Path

from playwright.async_api import ViewportSize
from pydantic import Field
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
    artifacts_dir: Path = Path("artifacts")
    max_steps: int = Field(default=25, ge=1, le=500, description="Decisions allowed per run.")
    max_consecutive_failures: int = Field(
        default=3,
        ge=1,
        le=50,
        description="Failed steps in a row (invalid answer, refused action, browser error) "
        "after which a run stops.",
    )

    @property
    def viewport(self) -> ViewportSize:
        return {"width": self.viewport_width, "height": self.viewport_height}
