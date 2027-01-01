"""What the README, the changelog and .env.example promise, against the code."""

import re
import tomllib
from pathlib import Path

import pytest

import browser_agent
from browser_agent.config import BrowserSettings, LLMSettings

REPO = Path(__file__).resolve().parents[2]


def read(name: str) -> str:
    return (REPO / name).read_text(encoding="utf-8")


def test_the_env_example_names_every_setting_with_its_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lines = re.findall(r"^(BROWSER_AGENT_\w+)=(.*)$", read(".env.example"), re.MULTILINE)
    expected = {f"BROWSER_AGENT_{name.upper()}" for name in BrowserSettings.model_fields}
    expected |= {f"BROWSER_AGENT_LLM_{name.upper()}" for name in LLMSettings.model_fields}
    assert {name for name, _ in lines} == expected

    for name in expected:
        monkeypatch.delenv(name, raising=False)
    defaults = (BrowserSettings(_env_file=None), LLMSettings(_env_file=None))
    for name, value in lines:
        monkeypatch.setenv(name, value)
    assert (BrowserSettings(_env_file=None), LLMSettings(_env_file=None)) == defaults


def test_the_readme_table_states_the_real_model_server_defaults() -> None:
    rows = dict(
        re.findall(r"^\| `BROWSER_AGENT_LLM_(\w+)` \| `?([^|`]+)`? \|", read("README.md"), re.M)
    )
    assert rows.pop("MODEL") == "(none, required)"
    assert rows.pop("API_KEY") == "(none)"
    defaults = LLMSettings.model_construct()
    assert rows == {
        name.upper(): f"{value:g}" if isinstance(value, float) else str(value)
        for name, value in defaults
        if name not in ("model", "api_key")
    }


def headings(text: str) -> set[str]:
    """The ``#section`` names GitHub gives the headings of a page."""
    return {
        re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        for heading in re.findall(r"^#+ (.+)$", without_code(text), re.MULTILINE)
    }


def without_code(text: str) -> str:
    return re.sub(r"^```.*?^```$", "", text, flags=re.DOTALL | re.MULTILINE)


@pytest.mark.parametrize(
    "name", ["README.md", "CHANGELOG.md", "docs/architecture.md", "docs/features.md"]
)
def test_links_to_files_and_sections_exist(name: str) -> None:
    targets = re.findall(r"\]\(([^)]+)\)", without_code(read(name)))
    assert targets
    for target in targets:
        if target.startswith("https://"):
            continue
        path, _, section = target.partition("#")
        page = (REPO / name).parent / path if path else REPO / name
        assert page.exists(), target
        if section:
            assert section in headings(page.read_text(encoding="utf-8")), target


def test_the_package_version_is_stated_once() -> None:
    project = tomllib.loads(read("pyproject.toml"))["project"]
    assert project["version"] == browser_agent.__version__
