from collections.abc import Iterator
from pathlib import Path

import pytest

from browser_agent.demo_server import DemoServer

DEMO_SITE = Path(__file__).resolve().parents[1] / "demo_site"


@pytest.fixture(scope="session")
def demo_server() -> Iterator[DemoServer]:
    with DemoServer(DEMO_SITE) as server:
        yield server
