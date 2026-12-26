"""Puts JARVIS together: starts what it needs, keeps it going, and takes it down at the end."""

import asyncio
import logging
import math
import time
from collections.abc import Coroutine
from contextlib import AsyncExitStack, aclosing
from typing import Any

from . import config as settings
from . import downloads, services
from .config import Config
from .console import HELP, Console
from .core import instant
from .core.core import Core
from .core.events import EventBus, Problem
from .core.expert import Expert
from .core.ollama import ModelError, ModelMissing, OllamaModel, client
from .core.quick import QuickAI
from .services import Server
from .voice.listener import Listener
from .voice.sound import AudioError
from .voice.speaker import Silence, Speaker
from .voice.tts import VoiceError, Voicevox

log = logging.getLogger(__name__)

# Ollama frees a model that was not used for this long. JARVIS asks for the models more often than
# that, so they stay; and in an Ollama that is not its own they are still gone soon after JARVIS is.
_KEEP = "30m"
_KEEP_FOR_NOW = "5m"
_HEARTBEAT = 60.0
# A voice that fails fails for every sentence; the user is told once in this many seconds.
_COMPLAINT_PAUSE = 60.0

_RUN_SETUP = "setup.bat を実行してください。"


def models(http: Any, config: Config) -> tuple[OllamaModel, OllamaModel]:
    """The quick model on the CPU and the expert on the GPU."""
    quick, expert = config.quick, config.expert
    return (
        OllamaModel(
            http,
            quick.model,
            {"num_gpu": 0, "num_thread": quick.threads, "num_ctx": quick.context, "temperature": 0},
            _KEEP,
        ),
        OllamaModel(
            http,
            expert.model,
            {"num_ctx": expert.context, "temperature": expert.temperature},
            _KEEP if expert.keep_loaded else _KEEP_FOR_NOW,
        ),
    )


class App:
    def __init__(self, config: Config, *, voice: bool) -> None:
        self._config = config
        self._with_voice = voice
        self._bus = EventBus()
        self._console = Console(self._bus)
        self._jobs: set[asyncio.Task[None]] = set()
        self._replies: set[asyncio.Task[None]] = set()
        self._listener: Listener | None = None
        self._complained = -math.inf

    async def run(self) -> None:
        self._console.note("JARVIS を起動しています…")
        async with AsyncExitStack() as at_end:
            try:
                core, mouth = await self._start(at_end)
                await self._converse(core, mouth)
            finally:
                self._console.note("終了しています…")
                for job in (*self._replies, *self._jobs):
                    job.cancel()
                await asyncio.gather(*self._replies, *self._jobs, return_exceptions=True)

    async def _start(self, at_end: AsyncExitStack[Any]) -> tuple[Core, Speaker | Silence]:
        config = self._config
        http = await at_end.enter_async_context(client(config.ollama_url))
        server = services.ollama(http)
        at_end.callback(server.close)
        quick, expert = models(http, config)
        at_end.push_async_callback(_unload, quick, expert)
        mouth, _ = await asyncio.gather(self._open_mouth(at_end), self._wake(server, quick))
        core = Core(
            quick=QuickAI(quick, config.quick.timeout),
            expert=Expert(expert, max_tokens=config.expert.max_tokens, timeout=config.expert.timeout),
            mouth=mouth,
            bus=self._bus,
            progress_after=config.expert.progress_after,
            on_sleep=self._sleep,
        )
        at_end.push_async_callback(core.stop)
        self._spawn(server.keep_up(_HEARTBEAT), "Ollama の見守り")
        self._spawn(self._keep_loaded(quick, expert), "モデルの常駐")
        if self._with_voice:
            self._listener = await self._open_ears(core, mouth)
        core.announce(instant.READY)
        if self._listener:
            self._listener.active = True
        return core, mouth

    async def _wake(self, server: Server, quick: OllamaModel) -> None:
        if not await server.ensure():
            why = "起動しませんでした" if server.command else "入っていません"
            self._tell(f"Ollama が{why}。{_RUN_SETUP}")
            return
        try:
            await quick.load()
        except ModelMissing:
            self._tell(f"即答用のモデル {quick.name} がありません。{_RUN_SETUP}")
        except ModelError as error:
            self._tell(f"即答用のモデルを読み込めません: {error}")

    async def _keep_loaded(self, quick: OllamaModel, expert: OllamaModel) -> None:
        """Keeps the models in memory for as long as JARVIS runs."""
        # The expert first: to make room for it, Ollama may drop the quick model.
        kept = (expert, quick) if self._config.expert.keep_loaded else (quick,)
        try:
            if not await expert.installed():
                self._tell(f"本格処理用のモデル {expert.name} がありません。{_RUN_SETUP}")
        except ModelError as error:
            log.warning("nothing is known about the expert: %s", error)
        before: list[str] = []
        while True:
            now = [await _hold(model) for model in kept]
            if now != before:
                log.info("in memory: %s", " / ".join(now))
            before = now
            await asyncio.sleep(_HEARTBEAT)

    async def _open_mouth(self, at_end: AsyncExitStack[Any]) -> Speaker | Silence:
        if not self._with_voice:
            return Silence()
        config = self._config.voice
        http = await at_end.enter_async_context(client(config.url))
        engine = services.voicevox(http, config.engine_path)
        at_end.callback(engine.close)
        if not await engine.ensure():
            why = "起動しませんでした" if engine.command else "入っていません"
            self._tell(f"VOICEVOX が{why}。声は出さず、文字だけで答えます。{_RUN_SETUP}")
            return Silence()
        voice = Voicevox(http, config, settings.home() / "data" / "voice")
        try:
            await voice.prepare()
            if voice.unmade(instant.fixed_phrases()):
                self._console.note("よく使う返事の声を作っています（初回だけ、1〜2分かかります）…")
            await voice.preload(instant.fixed_phrases())
            from .voice.audio import Loudspeaker

            loudspeaker = Loudspeaker(config.device)
        except (VoiceError, AudioError, ImportError, OSError) as error:
            self._tell(f"声を出せないので、文字だけで答えます: {error}")
            return Silence()
        at_end.callback(loudspeaker.close)
        self._spawn(engine.keep_up(_HEARTBEAT), "VOICEVOX の見守り")
        speaker = Speaker(voice, loudspeaker, self._voice_failed)
        self._spawn(speaker.run(), "読み上げ")
        return speaker

    async def _open_ears(self, core: Core, mouth: Speaker | Silence) -> Listener | None:
        if downloads.missing_speech_models():
            self._tell(f"音声認識のモデルがありません。文字で入力できます。{_RUN_SETUP}")
            return None
        config = self._config.mic
        try:
            from .voice.audio import Microphone
            from .voice.stt import ReazonSpeech
            from .voice.vad import Endpointer, SileroVad

            microphone = Microphone(config.device, self._tell)
            stt = await asyncio.to_thread(ReazonSpeech, downloads.folder(), config.threads)
            vad = SileroVad(downloads.VAD.path, config.sensitivity)
        except (AudioError, ImportError, OSError, RuntimeError) as error:
            self._tell(f"マイクを使えないので、文字で入力してください: {error}")
            return None

        def turned(on: bool) -> None:
            core.listening = on
            self._console.note("マイク: オン" if on else "マイク: オフ（Enter でオン）")

        listener = Listener(
            Endpointer(vad, end_silence=config.end_silence),
            stt,
            mouth,
            on_heard=lambda text, stopped: core.handle(text, by_voice=True, heard=stopped),
            on_active=turned,
            busy=lambda: bool(core.tasks.active) or not mouth.idle,
            idle_after=config.idle_after,
        )
        self._spawn(listener.run(microphone.frames()), "音声入力")
        return listener

    async def _converse(self, core: Core, mouth: Speaker | Silence) -> None:
        async with aclosing(self._console.lines()) as lines:
            async for line in lines:
                match line:
                    case "":
                        if not mouth.interrupt():
                            self._toggle_microphone()
                    case "/quit":
                        return
                    case "/stop":
                        await core.stop()
                        self._console.note(instant.STOPPED)
                    case _ if line.startswith("/"):
                        self._console.note(HELP)
                    case _:
                        reply = asyncio.create_task(core.handle(line, by_voice=False))
                        self._replies.add(reply)
                        reply.add_done_callback(self._replies.discard)
        if not self._console.interactive:
            # The input was a file that has come to its end; the answers have not.
            while self._replies or core.tasks.active or not mouth.idle:
                await asyncio.sleep(0.1)

    def _toggle_microphone(self) -> None:
        if self._listener:
            self._listener.active = not self._listener.active
        elif self._console.interactive:
            self._console.note("マイクは使えません。文字で入力してください。")

    def _sleep(self) -> None:
        if self._listener:
            self._listener.active = False

    def _spawn(self, work: Coroutine[Any, Any, None], what: str) -> None:
        """Runs something that is meant to go on until the end."""

        async def watch() -> None:
            try:
                await work
            except Exception as error:
                log.exception("%s stopped", what)
                self._tell(f"{what}が止まりました: {error}（詳しくは data/logs/jarvis.log）")

        job = asyncio.create_task(watch(), name=what)
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    def _voice_failed(self, error: Exception) -> None:
        log.warning("no voice: %s", error)
        if time.monotonic() - self._complained > _COMPLAINT_PAUSE:
            self._complained = time.monotonic()
            self._tell(f"声を出せません: {error}")

    def _tell(self, text: str) -> None:
        self._bus.publish(Problem(text))


async def _hold(model: OllamaModel) -> str:
    """Loads the model, or just lets it stay on; says how that went."""
    try:
        await model.load()
        return str(await model.resident())
    except ModelError as error:
        return f"not {model.name}: {error}"


async def _unload(*loaded: OllamaModel) -> None:
    """Gives the memory back at once instead of after the keep-alive time."""
    for model in loaded:
        try:
            async with asyncio.timeout(5):
                await model.unload()
        except (ModelError, TimeoutError) as error:
            log.info("%s was not unloaded: %s", model.name, error)
