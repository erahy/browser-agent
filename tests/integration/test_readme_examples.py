"""The complete Python examples of the README, run as written in real headless Chromium."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
EXAMPLES = [
    block
    for block in re.findall(
        r"```python\n(.*?)```", (REPO / "README.md").read_text(encoding="utf-8"), re.DOTALL
    )
    if "asyncio.run(" in block
]
EXPECTED = {
    "SubmitAction(agent_id=keywords.agent_id)": [
        "200 Search - Laptop Shop (demo)",
        "e4 searchbox Keywords",
        "search.html?q=lumen",
    ],
    "ScriptedDecisionModel(\n    [": [
        "finished Lumen 13 and Lumen 15 Studio have Ryzen processors",
        "3 finish ()",
    ],
    'scenario("filter-by-price-and-stock")': [
        "1 matching laptop(s): Aero 14",
        "met all 5 criteria passed",
    ],
}
"""Something only one example contains, and lines or parts of lines it must print."""


@pytest.mark.browser
@pytest.mark.parametrize("marker", EXPECTED, ids=["actions", "scripted-run", "goal-check"])
def test_a_readme_example_prints_what_it_should(marker: str) -> None:
    [example] = [block for block in EXAMPLES if marker in block]
    env = {k: v for k, v in os.environ.items() if not k.startswith("BROWSER_AGENT_")}
    done = subprocess.run(
        [sys.executable, "-c", example],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=REPO,
        env=env,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    for part in EXPECTED[marker]:
        assert part in done.stdout


def test_every_complete_example_is_run() -> None:
    assert len(EXAMPLES) == len(EXPECTED)
