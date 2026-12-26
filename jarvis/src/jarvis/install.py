"""`jarvis setup`: fetches whatever is missing. It can be run again at any time."""

import shutil
import sys
import time
from collections.abc import Awaitable, Callable

from . import config as settings
from . import downloads, services
from .app import models
from .config import Config
from .core import instant
from .core.ollama import ModelError, client
from .doctor import doctor
from .downloads import DownloadFailed
from .voice.tts import VoiceError, Voicevox

# The first start takes much longer than any other: Windows checks every new file for viruses.
_FIRST_START = 180.0


async def install(config: Config) -> bool:
    _write_config()
    steps: list[tuple[str, Callable[[Config], Awaitable[None]]]] = [
        ("音声認識のモデル", _speech_models),
        ("AI のモデル", _language_models),
        ("声（VOICEVOX）", _voice),
    ]
    for number, (what, step) in enumerate(steps, 1):
        print(f"\n[{number}/{len(steps)}] {what}", flush=True)
        try:
            await step(config)
        except (DownloadFailed, ModelError, VoiceError, OSError) as error:
            print(f"  失敗しました: {error}", flush=True)
    print("\n確認", flush=True)
    return await doctor(config)


def _write_config() -> None:
    file = settings.home() / "config.toml"
    example = settings.home() / "config.example.toml"
    if not file.exists() and example.exists():
        shutil.copyfile(example, file)
        print(f"設定ファイルを作りました: {file}")


async def _speech_models(config: Config) -> None:
    for download in downloads.missing_speech_models():
        with _Progress(download.name) as progress:
            await downloads.fetch(download, progress)


async def _language_models(config: Config) -> None:
    async with client(config.ollama_url) as http:
        server = services.ollama(http)
        try:
            if not await server.ensure(_FIRST_START):
                raise ModelError("Ollama が起動しません。https://ollama.com/download から入れてください。")
            for model in models(http, config):
                with _Progress(model.name) as progress:
                    await model.pull(progress)
        finally:
            server.close()


async def _voice(config: Config) -> None:
    async with client(config.voice.url) as http:
        engine = services.voicevox(http, config.voice.engine_path)
        if not engine.command and not await engine.version():
            with _Progress("VOICEVOX エンジン") as progress:
                await downloads.fetch_voicevox(progress)
            engine = services.voicevox(http, config.voice.engine_path)
        try:
            if not await engine.ensure(_FIRST_START):
                raise VoiceError("VOICEVOX が起動しません。")
            voice = Voicevox(http, config.voice, settings.home() / "data" / "voice")
            await voice.prepare()
            phrases = instant.fixed_phrases()
            with _Progress("よく使う返事の声", "個") as progress:
                await voice.preload(phrases, lambda made: progress(made, len(phrases)))
        finally:
            engine.close()


class _Progress:
    """One line on the screen that is written over as the work goes on."""

    def __init__(self, what: str, unit: str = "MB") -> None:
        self._what = what
        self._unit = unit
        self._shown = 0.0
        self._line = ""

    def __enter__(self) -> "_Progress":
        self._write(f"  {self._what} …")
        return self

    def __call__(self, done: int, size: int) -> None:
        now = time.monotonic()
        if now - self._shown < 0.5 and done < size:
            return
        self._shown = now
        if self._unit == "MB":
            done, size = round(done / 1e6), round(size / 1e6)
        self._write(f"  {self._what} … {done:,} / {size:,} {self._unit}")

    def __exit__(self, kind: object, error: object, trace: object) -> None:
        self._write(f"  {self._what} … {'失敗' if error else '完了'}")
        print(flush=True)

    def _write(self, line: str) -> None:
        # In a file each state would become a line of its own, so only the last one is written there.
        if sys.stdout.isatty() or line.endswith(("完了", "失敗")):
            print(f"\r{line.ljust(len(self._line))}", end="", flush=True)
        self._line = line
