import urllib.error
import urllib.request
from pathlib import Path

import pytest

from browser_agent.demo_server import DemoServer


def test_serves_demo_site(demo_server: DemoServer) -> None:
    assert demo_server.base_url.startswith("http://127.0.0.1:")
    with urllib.request.urlopen(demo_server.url("index.html"), timeout=5) as response:
        assert response.status == 200
        assert b"Laptops" in response.read()


def test_missing_page_is_404(demo_server: DemoServer) -> None:
    with pytest.raises(urllib.error.HTTPError) as info:
        urllib.request.urlopen(demo_server.url("missing.html"), timeout=5)
    assert info.value.code == 404


def test_rejects_directory_without_index(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        DemoServer(tmp_path)


def test_base_url_requires_running_server(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<p>hi</p>", encoding="utf-8")
    server = DemoServer(tmp_path)
    with pytest.raises(RuntimeError):
        _ = server.base_url
    with server:
        assert server.base_url
    with pytest.raises(RuntimeError):
        _ = server.base_url
