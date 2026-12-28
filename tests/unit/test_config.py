from pathlib import Path

import pytest
from pydantic import ValidationError

from browser_agent.config import BrowserSettings


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    for name in (
        "HEADLESS",
        "VIEWPORT_WIDTH",
        "VIEWPORT_HEIGHT",
        "NAVIGATION_TIMEOUT_MS",
        "ACTION_TIMEOUT_MS",
        "MAX_WAIT_MS",
        "ARTIFACTS_DIR",
        "MAX_STEPS",
        "MAX_CONSECUTIVE_FAILURES",
        "MAX_GOAL_RETRIES",
    ):
        monkeypatch.delenv(f"BROWSER_AGENT_{name}", raising=False)


def test_defaults() -> None:
    settings = BrowserSettings()
    assert settings.headless is True
    assert settings.viewport == {"width": 1280, "height": 800}
    assert settings.navigation_timeout_ms == 15_000
    assert settings.action_timeout_ms == 5_000
    assert settings.max_wait_ms == 5_000
    assert settings.artifacts_dir == Path("artifacts")
    assert settings.max_steps == 25
    assert settings.max_consecutive_failures == 3
    assert settings.max_repeated_steps == 3
    assert settings.max_goal_retries == 1


def test_reads_prefixed_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROWSER_AGENT_HEADLESS", "false")
    monkeypatch.setenv("BROWSER_AGENT_VIEWPORT_WIDTH", "1024")
    monkeypatch.setenv("BROWSER_AGENT_VIEWPORT_HEIGHT", "768")
    monkeypatch.setenv("BROWSER_AGENT_NAVIGATION_TIMEOUT_MS", "2500")
    monkeypatch.setenv("BROWSER_AGENT_ACTION_TIMEOUT_MS", "750")
    monkeypatch.setenv("BROWSER_AGENT_MAX_WAIT_MS", "1500")
    monkeypatch.setenv("BROWSER_AGENT_ARTIFACTS_DIR", "out/run")
    monkeypatch.setenv("BROWSER_AGENT_MAX_GOAL_RETRIES", "0")

    settings = BrowserSettings()

    assert settings.headless is False
    assert settings.viewport == {"width": 1024, "height": 768}
    assert settings.navigation_timeout_ms == 2500
    assert settings.action_timeout_ms == 750
    assert settings.max_wait_ms == 1500
    assert settings.artifacts_dir == Path("out/run")
    assert settings.max_goal_retries == 0


def test_reads_dotenv_file(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("BROWSER_AGENT_ACTION_TIMEOUT_MS=1234\n", encoding="utf-8")
    assert BrowserSettings().action_timeout_ms == 1234


def test_ignores_unrelated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROWSER_AGENT_UNKNOWN_OPTION", "1")
    assert BrowserSettings().headless is True


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("navigation_timeout_ms", 0),
        ("navigation_timeout_ms", -5),
        ("action_timeout_ms", 0),
        ("action_timeout_ms", 120_001),
        ("max_wait_ms", 0),
        ("max_wait_ms", 60_001),
        ("viewport_width", 100),
        ("viewport_height", 10_000),
        ("max_steps", 0),
        ("max_steps", 501),
        ("max_consecutive_failures", 0),
        ("max_repeated_steps", -1),
        ("max_repeated_steps", 51),
        ("max_goal_retries", -1),
        ("max_goal_retries", 11),
    ],
)
def test_rejects_out_of_range_values(field: str, value: int) -> None:
    with pytest.raises(ValidationError, match=field):
        BrowserSettings.model_validate({field: value})


def test_rejects_invalid_environment_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROWSER_AGENT_ACTION_TIMEOUT_MS", "soon")
    with pytest.raises(ValidationError, match="action_timeout_ms"):
        BrowserSettings()


def test_is_immutable() -> None:
    settings = BrowserSettings()
    with pytest.raises(ValidationError):
        settings.headless = False  # type: ignore[misc]
