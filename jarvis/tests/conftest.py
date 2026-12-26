"""Stand-ins for everything that is slow, loud or not there on a test machine."""

import json
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        # A client that hangs up in the middle of an answer is part of the tests.
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)


class StubServer:
    """A real HTTP server with scripted answers.

    A route maps "METHOD /path" to a function that gets the request and
    returns the answer: bytes, something to send as JSON, or a list of lines
    to stream, in which a number is a pause in seconds.
    """

    def __init__(self) -> None:
        self.routes: dict[str, Callable[[Any], Any]] = {}
        self.requests: list[tuple[str, Any]] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _answer(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                path, _, query = self.path.partition("?")
                request = json.loads(body) if body and body != b"null" else query
                stub.requests.append((path, request))
                route = stub.routes.get(f"{self.command} {path}")
                self._send(route(request) if route else None)

            do_GET = do_POST = _answer

            def _send(self, answer: Any) -> None:
                if isinstance(answer, tuple):
                    status, answer = answer
                else:
                    status = 404 if answer is None else 200
                self.send_response(status)
                if isinstance(answer, list) and status == 200:
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for line in answer:
                        if isinstance(line, int | float):
                            time.sleep(line)
                            continue
                        data = json.dumps(line).encode() + b"\n"
                        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                    return
                data = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = _Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def stub() -> Iterator[StubServer]:
    server = StubServer()
    yield server
    server.close()


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No test touches the real config.toml and data folder."""
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    return tmp_path
