import asyncio
import subprocess
import sys
import textwrap
from pathlib import Path

import psutil
import pytest
from conftest import StubServer

from jarvis import services
from jarvis.core.ollama import client
from jarvis.services import Server

PROGRAM = textwrap.dedent("""
    import http.server, os, sys
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(f'"{os.environ["VERSION"]}"'.encode())
        def log_message(self, *a): pass
    http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
""")


@pytest.fixture
def port() -> int:
    import socket

    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        return int(free.getsockname()[1])


async def test_a_running_server_is_left_alone(stub: StubServer) -> None:
    stub.routes["GET /api/version"] = lambda query: {"version": "0.40.26"}
    async with client(stub.url) as http:
        server = Server("Ollama", http, "/api/version", ["this program does not exist"])
        assert await server.ensure()
        server.close()
        assert await server.version() == "0.40.26"


async def test_a_server_that_jarvis_started_ends_with_it(port: int, home: Path) -> None:
    async with client(f"http://127.0.0.1:{port}") as http:
        command = [sys.executable, "-c", PROGRAM, str(port)]
        server = Server("Test", http, "/version", command, {"VERSION": "1.0"})
        assert await server.version() is None
        assert await server.ensure(wait=20)
        assert await server.version() == "1.0"
        server.close()
        assert await server.version() is None
    assert (home / "data" / "logs" / "test.log").exists()


async def test_a_server_that_dies_is_started_again(port: int) -> None:
    async with client(f"http://127.0.0.1:{port}") as http:
        command = [sys.executable, "-c", PROGRAM, str(port)]
        server = Server("Test", http, "/version", command, {"VERSION": "1.0"})
        assert await server.ensure(wait=20)
        watch = asyncio.create_task(server.keep_up(every=0.05))
        assert server._process
        server._process.kill()
        server._process.wait()
        async with asyncio.timeout(20):
            while not await server.version():
                await asyncio.sleep(0.05)
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)
        server.close()


async def test_a_program_that_fails_is_noticed_at_once(port: int) -> None:
    async with client(f"http://127.0.0.1:{port}") as http:
        assert not await Server("Test", http, "/version", None).ensure()
        assert not await Server("Test", http, "/version", ["this program does not exist"]).ensure()
        async with asyncio.timeout(20):
            assert not await Server("Test", http, "/version", [sys.executable, "-c", "exit(3)"]).ensure()


async def test_another_program_may_be_faster(stub: StubServer, home: Path) -> None:
    """Then the server that JARVIS starts finds its port taken and ends, but there is one all the same."""
    up = home / "up"
    stub.routes["GET /api/version"] = lambda query: {"version": "0.40.26"} if up.exists() else None
    late = [sys.executable, "-c", "import pathlib, sys; pathlib.Path(sys.argv[1]).touch(); exit(1)", str(up)]
    async with client(stub.url) as http:
        server = Server("Ollama", http, "/api/version", late)
        assert await server.ensure(wait=20)
        server.close()


async def test_ollama_runs_where_the_settings_say(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda name: f"/programs/{name}")
    async with client("http://127.0.0.1:11435") as http:
        server = services.ollama(http)
        assert server.command == ["/programs/ollama", "serve"]
        assert server.environment["OLLAMA_HOST"] == "127.0.0.1:11435"
    # One on another computer can't be started from here.
    async with client("http://192.168.0.5:11434") as http:
        assert services.ollama(http).command is None
        assert services.voicevox(http, sys.executable).command is None


async def test_the_command_for_voicevox(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(home / "local"))
    monkeypatch.setenv("PROGRAMFILES", str(home / "programs"))
    async with client("http://127.0.0.1:50021") as http:
        assert services.voicevox(http, "").command is None
        app = home / "local/Programs/VOICEVOX/vv-engine/run.exe"
        own = services.engine_folder() / ("run.exe" if sys.platform == "win32" else "run")
        chosen = home / "elsewhere" / "run.exe"
        for program, setting in ((app, ""), (own, ""), (chosen, str(chosen))):
            program.parent.mkdir(parents=True)
            program.touch()
            assert services.voicevox(http, setting).command == [
                str(program),
                "--host",
                "127.0.0.1",
                "--port",
                "50021",
            ]
        # A path that is wrong must not lead to some other program.
        assert services.voicevox(http, str(home / "nowhere.exe")).command is None


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows needs a job for this")
def test_nothing_is_left_when_jarvis_is_killed() -> None:
    """Closing the window kills JARVIS without a chance to clean up."""
    script = textwrap.dedent("""
        import subprocess, sys, time
        from jarvis import winjob
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        winjob.tie(child.pid)
        print(child.pid, flush=True)
        time.sleep(60)
    """)
    jarvis = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    assert jarvis.stdout
    child = psutil.Process(int(jarvis.stdout.readline()))
    assert child.is_running()
    jarvis.kill()
    jarvis.wait()
    child.wait(timeout=10)
