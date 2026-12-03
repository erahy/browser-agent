from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from browser_agent.browser import BrowserSession
from browser_agent.config import BrowserSettings


@pytest.fixture
def settings(tmp_path: Path) -> BrowserSettings:
    return BrowserSettings(
        headless=True,
        navigation_timeout_ms=10_000,
        action_timeout_ms=3_000,
        artifacts_dir=tmp_path / "artifacts",
    )


@pytest.fixture
async def session(settings: BrowserSettings) -> AsyncIterator[BrowserSession]:
    async with BrowserSession(settings) as browser_session:
        yield browser_session
