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

    @property
    def viewport(self) -> ViewportSize:
        return {"width": self.viewport_width, "height": self.viewport_height}
