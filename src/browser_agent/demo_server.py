"""Serve the static demo site from a background thread on an ephemeral local port.

Run ``python -m browser_agent.demo_server`` from the repository root to browse it.
"""

import argparse
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import Any, Self

DEFAULT_ROOT = Path("demo_site")


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


class DemoServer:
    """Static file server for ``demo_site/`` bound to 127.0.0.1."""

    def __init__(self, root: Path = DEFAULT_ROOT, *, host: str = "127.0.0.1", port: int = 0):
        resolved = root.resolve()
        if not (resolved / "index.html").is_file():
            raise FileNotFoundError(f"No demo site index.html found in {resolved}")
        self.root = resolved
        self._host = host
        self._port = port
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()

    @property
    def base_url(self) -> str:
        if self._server is None:
            raise RuntimeError("The demo server is not running.")
        host, port = self._server.server_address[:2]
        return f"http://{host!s}:{port}"

    def url(self, path: str = "/") -> str:
        return self.base_url + "/" + path.lstrip("/")

    def start(self) -> None:
        if self._server is not None:
            raise RuntimeError("The demo server is already running.")
        handler = partial(_QuietHandler, directory=str(self.root))
        self._server = ThreadingHTTPServer((self._host, self._port), handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="demo-site-server", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=5)


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the local demo site.")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = DemoServer(args.root, port=args.port)
    server.start()
    print(f"Serving {server.root} at {server.base_url}/ (Ctrl+C to stop)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


if __name__ == "__main__":
    main()
