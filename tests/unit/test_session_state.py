from pathlib import Path

import pytest

from browser_agent.browser import BrowserSession
from browser_agent.config import BrowserSettings
from browser_agent.errors import SessionNotStartedError


def test_unstarted_session_has_no_page() -> None:
    session = BrowserSession(BrowserSettings(artifacts_dir=Path("unused")))
    assert session.is_started is False
    with pytest.raises(SessionNotStartedError):
        _ = session.page


async def test_navigate_requires_started_session() -> None:
    session = BrowserSession(BrowserSettings(artifacts_dir=Path("unused")))
    with pytest.raises(SessionNotStartedError):
        await session.navigate("http://127.0.0.1/")


async def test_close_without_start_is_a_no_op() -> None:
    session = BrowserSession(BrowserSettings(artifacts_dir=Path("unused")))
    await session.close()
    await session.close()


def test_artifacts_are_grouped_per_session() -> None:
    session = BrowserSession(BrowserSettings(artifacts_dir=Path("out")), session_id="run-1")
    assert session.artifacts_dir == Path("out") / "run-1"
