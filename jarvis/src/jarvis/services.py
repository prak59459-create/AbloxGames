"""Ollama and the VOICEVOX engine: found when they are running, started when they are not."""

import asyncio
import logging
import os
import shutil
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

import httpx
import psutil

from . import config, winjob

log = logging.getLogger(__name__)

# Only a server on this computer can be started from here.
_HERE = ("127.0.0.1", "localhost", "::1")


class Server:
    """A program that JARVIS talks to.

    One that is already running is used as it is and left running. One that
    JARVIS had to start ends with JARVIS.
    """

    def __init__(
        self,
        name: str,
        http: httpx.AsyncClient,
        health: str,
        command: list[str] | None,
        environment: dict[str, str] | None = None,
    ) -> None:
        self.name = name
        self.command = command
        self.environment = environment or {}
        self._http = http
        self._health = health
        self._process: subprocess.Popen[bytes] | None = None

    async def version(self) -> str | None:
        """What the running server calls its version; None if it does not answer."""
        try:
            answer = await self._http.get(self._health, timeout=3)
            answer.raise_for_status()
            said = answer.json()
        except (httpx.HTTPError, ValueError):
            return None
        return str(said.get("version")) if isinstance(said, dict) else str(said)

    async def ensure(self, wait: float = 60.0) -> bool:
        """Starts the server if it is not running; False if that did not work."""
        if await self.version():
            return True
        if not self.command:
            return False
        self.close()
        try:
            self._process = self._start(self.command)
        except OSError as error:
            log.warning("%s can't be started: %s", self.name, error)
            return False
        end = time.monotonic() + wait
        while time.monotonic() < end:
            # One that ends at once may have found its port taken: another program was faster, and that will do.
            ended = self._process.poll() is not None
            if await self.version():
                log.info("%s is up", self.name)
                return True
            if ended:
                break
            await asyncio.sleep(0.25)
        log.warning("%s did not come up", self.name)
        self.close()
        return False

    async def keep_up(self, every: float) -> None:
        """Starts the server again should it ever end."""
        while True:
            await asyncio.sleep(every)
            await self.ensure()

    def _start(self, command: list[str]) -> subprocess.Popen[bytes]:
        logs = config.home() / "data" / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        log.info("starting %s", command)
        with (logs / f"{self.name.lower()}.log").open("wb") as output:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                env={**os.environ, **self.environment},
                # Ctrl+C is meant for JARVIS, which then ends its servers in the right order.
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                start_new_session=True,
            )
        if sys.platform == "win32":
            try:
                winjob.tie(process.pid)
            except OSError as error:
                log.warning("%s may outlive JARVIS: %s", self.name, error)
        return process

    def close(self) -> None:
        """Ends the server if JARVIS started it."""
        process, self._process = self._process, None
        if process is None:
            return
        family: list[psutil.Process] = []
        with suppress(psutil.NoSuchProcess):
            parent = psutil.Process(process.pid)
            family = [*parent.children(recursive=True), parent]
        for member in family:
            with suppress(psutil.NoSuchProcess):
                member.terminate()
        for member in psutil.wait_procs(family, timeout=5)[1]:
            with suppress(psutil.NoSuchProcess):
                member.kill()
        process.wait()


def ollama(http: httpx.AsyncClient) -> Server:
    """An Ollama of JARVIS's own, next to the one that the Ollama app may be running.

    Both use the same models. This one ends with JARVIS, however that happens,
    and frees the memory; and it can be started with settings that suit JARVIS.
    """
    program = shutil.which("ollama") or _first([_local("Programs/Ollama/ollama.exe")])
    url = http.base_url
    return Server(
        "Ollama",
        http,
        "/api/version",
        [program, "serve"] if program and url.host in _HERE else None,
        {
            "OLLAMA_HOST": f"{url.host}:{url.port or 80}",
            # Downloads that the app has not finished are not for this one to clear away.
            "OLLAMA_NOPRUNE": "1",
            # Without this every conversation that is over stays in RAM, up to 8 GB per model.
            "LLAMA_ARG_CACHE_RAM": "0",
        },
    )


def voicevox(http: httpx.AsyncClient, engine_path: str) -> Server:
    places = [
        engine_folder() / ("run.exe" if sys.platform == "win32" else "run"),
        # The VOICEVOX app brings the same engine along.
        _local("Programs/VOICEVOX/vv-engine/run.exe"),
        Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "VOICEVOX/vv-engine/run.exe",
    ]
    program = _first([Path(engine_path)] if engine_path else places)
    url = http.base_url
    start = [program, "--host", url.host, "--port", str(url.port or 80)] if program else None
    return Server("VOICEVOX", http, "/version", start if url.host in _HERE else None)


def engine_folder() -> Path:
    """Where `jarvis setup` puts the VOICEVOX engine."""
    return config.home() / "data" / "voicevox_engine"


def _local(path: str) -> Path:
    return Path(os.environ.get("LOCALAPPDATA", "~/AppData/Local")).expanduser() / path


def _first(paths: list[Path]) -> str | None:
    return next((str(p) for p in paths if p.is_file()), None)
