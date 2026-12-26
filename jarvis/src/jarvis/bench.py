"""`jarvis bench`: measures how fast JARVIS is on this computer and what it takes up.

The figures decide which models fit; they are written to data/bench as well.
"""

import asyncio
import statistics
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from contextlib import AsyncExitStack, aclosing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import psutil

from . import config as settings
from . import downloads, services, system
from .app import models
from .config import Config
from .core import instant
from .core.core import Core
from .core.events import EventBus
from .core.expert import Expert
from .core.ollama import ModelError, OllamaModel, client
from .core.quick import QuickAI
from .voice.listener import Listener
from .voice.sound import MIC_BLOCK, MIC_RATE, SPEAKER_RATE, Samples
from .voice.speaker import Speaker
from .voice.tts import VoiceError, Voicevox

_SMALL_TALK = (
    "今日は寒いね",
    "お腹すいたな",
    "なんか暇だなあ",
    "いい天気だね",
    "やっと仕事が終わったよ",
    "雨が降ってきた",
    "新しい靴を買ったんだ",
    "明日から旅行なんだ",
)
_FIXED = ("おはよう", "ありがとう", "お疲れさま")
_QUESTIONS = ("富士山の高さを教えて", "眠れないときはどうしたらいい", "虹が見えるのはどうして")
_LONG_QUESTION = "量子コンピュータの仕組みを、高校生にも分かるように、800字くらいで説明してください。"
# A computer that needs longer than this for an answer is too slow for the model.
_LONGEST_WAIT = 60.0
_NEW_SENTENCE = "今日もよく働きましたので、早めに休みましょう。"


class _Report:
    def __init__(self) -> None:
        self._lines: list[str] = []

    def title(self, text: str) -> None:
        self._put("")
        self._put(f"## {text}")
        self._put("")

    def add(self, what: str, result: str) -> None:
        self._put(f"- {what}: {result}")

    def times(self, what: str, seconds: list[float]) -> None:
        if seconds:
            middle, worst = statistics.median(seconds) * 1000, max(seconds) * 1000
            self.add(what, f"中央値 {middle:,.0f} ms / 最大 {worst:,.0f} ms（{len(seconds)} 回）")
        else:
            self.add(what, "測れませんでした")

    def save(self) -> Path:
        folder = settings.home() / "data" / "bench"
        folder.mkdir(parents=True, exist_ok=True)
        now = datetime.now()
        file = folder / f"{now:%Y%m%d-%H%M%S}.md"
        file.write_text(
            f"# JARVIS の測定 {now:%Y-%m-%d %H:%M}\n" + "\n".join(self._lines) + "\n", encoding="utf-8"
        )
        return file

    def _put(self, line: str) -> None:
        self._lines.append(line)
        print(line, flush=True)


async def bench(config: Config, *, soak: float) -> bool:
    report = _Report()
    report.title("パソコン")
    report.add("構成", system.summary())
    found = system.gpu()
    report.add("GPU", f"{found.name} / VRAM {found.total} MiB / ドライバ {found.driver}" if found else "なし")
    async with AsyncExitStack() as at_end:
        http = await at_end.enter_async_context(client(config.ollama_url))
        server = services.ollama(http)
        at_end.callback(server.close)
        if not await server.ensure():
            print("Ollama が動いていないので測れません。`jarvis doctor` で確認してください。")
            return False
        quick, expert = models(http, config)
        try:
            await _measure_quick(report, config, quick, expert)
            await _measure_expert(report, expert)
            await _measure_together(report, config, quick, expert)
            await _measure_conversation(report, at_end, config, quick, expert, soak)
        except (ModelError, VoiceError) as error:
            report.add("途中で止まりました", str(error))
            return False
        finally:
            for model in (quick, expert):
                await model.unload()
            print(f"\n結果を保存しました: {report.save()}")
    return True


async def _measure_quick(report: _Report, config: Config, quick: OllamaModel, expert: OllamaModel) -> None:
    report.title(f"Quick AI（CPU・RAM 常駐）: {quick.name}")
    await _unload(expert)
    await _unload(quick)
    before = {p.pid for p in _runners()}
    report.add("RAM への読み込み", f"{await _timed(quick.load()):.1f} 秒")
    runners = [p for p in _runners() if p.pid not in before]
    # The first answer reads the instructions; every later one finds them in the cache.
    ai = QuickAI(quick, config.quick.timeout)
    await _first_and_whole(ai.stream("こんにちは"))
    first, whole = [], []
    with _cpu(runners) as busy:
        for text in _SMALL_TALK:
            a, b = await _first_and_whole(ai.stream(text))
            first.append(a)
            whole.append(b)
    report.times("最初の文字まで", first)
    report.times("短い返事の完成まで", whole)
    await asyncio.sleep(2)
    with _cpu(runners) as idle:
        await asyncio.sleep(5)
    report.add("使用メモリ（RAM）", f"{system.memory_of(runners):,} MiB")
    report.add("CPU 使用率", f"返事を作る間 {busy():.0f}% / 待機中 {idle():.1f}%（全スレッドで 100%）")


async def _measure_expert(report: _Report, expert: OllamaModel) -> None:
    report.title(f"本格処理用のモデル（GPU）: {expert.name}")
    before = system.gpu()
    async with _Peak() as peak:
        report.add("GPU への読み込み", f"{await _timed(expert.load()):.1f} 秒")
        resident = await expert.resident()
        if before and resident and resident.size:
            report.add("GPU に載っている割合", f"{resident.size_vram / resident.size:.0%}")
        first, _ = await _first_and_whole(
            expert.stream([{"role": "user", "content": _LONG_QUESTION}], max_tokens=200)
        )
    report.add("最初の文字まで", f"{first * 1000:,.0f} ms")
    if expert.stats:
        report.add("生成の速さ", f"{expert.stats.tokens_per_second:.1f} トークン/秒")
    if before and peak.highest:
        report.add(
            "VRAM の最大使用量", f"{peak.highest:,} / {before.total:,} MiB（読み込み前 {before.used:,} MiB）"
        )


async def _measure_together(report: _Report, config: Config, quick: OllamaModel, expert: OllamaModel) -> None:
    report.title("本格処理を進めながらの Quick AI")
    await quick.load()
    ai = QuickAI(quick, config.quick.timeout)
    await _first_and_whole(ai.stream("こんにちは"))
    work = expert.stream([{"role": "user", "content": _LONG_QUESTION}], max_tokens=1500)
    async with aclosing(work):
        await anext(work)
        going_on = asyncio.create_task(_drain(work))
        first, whole = [], []
        end = time.monotonic() + 15
        for text in _SMALL_TALK:
            if going_on.done() or time.monotonic() > end:
                break
            a, b = await _first_and_whole(ai.stream(text))
            first.append(a)
            whole.append(b)
        going_on.cancel()
        await asyncio.gather(going_on, return_exceptions=True)
    report.times("最初の文字まで", first)
    report.times("短い返事の完成まで", whole)


async def _measure_conversation(
    report: _Report,
    at_end: AsyncExitStack[Any],
    config: Config,
    quick: OllamaModel,
    expert: OllamaModel,
    soak: float,
) -> None:
    """Speaks to JARVIS with a made-up voice and listens for the answer, with no real sound."""
    report.title("音声での会話（話し終わってから声が返るまで）")
    http = await at_end.enter_async_context(client(config.voice.url))
    engine = services.voicevox(http, config.voice.engine_path)
    at_end.callback(engine.close)
    if downloads.missing_speech_models() or not await engine.ensure():
        report.add("結果", "音声認識のモデルか VOICEVOX がないので測れませんでした")
        return
    voice = Voicevox(http, config.voice, settings.home() / "data" / "voice")
    await voice.prepare()
    await voice.preload(instant.fixed_phrases())
    report.add("新しい一文の音声合成", f"{await _timed(voice.synthesize(_NEW_SENTENCE)) * 1000:,.0f} ms")
    async with _Room(config, voice, quick, expert) as room:
        await room.ask(_FIXED[0])
        for what, texts in (("定型の返事", _FIXED), ("Quick AI の返事", _SMALL_TALK[:4])):
            report.times(what, [w for text in texts if (w := (await room.ask(text)).get("first reply"))])
        waits = [await room.ask(text, until="answer") for text in _QUESTIONS]
        report.times("本格処理の受付の返事", [w["first reply"] for w in waits if "first reply" in w])
        report.times("本格処理の答え", [w["answer"] for w in waits if "answer" in w])
        if soak:
            await _soak(report, room, soak)


async def _soak(report: _Report, room: "_Room", minutes: float) -> None:
    report.title(f"続けて動かしたときのメモリ（{minutes:g} 分、始め → 半分 → 終わり）")
    turns = 0
    # Caches fill up at first. What still grows in the second half goes on growing.
    seen = [_memory()]
    for _ in range(2):
        end = time.monotonic() + minutes * 30
        while time.monotonic() < end:
            text = (*_FIXED, *_SMALL_TALK, *_QUESTIONS)[turns % 14]
            await room.ask(text, until="answer" if text in _QUESTIONS else "first reply")
            turns += 1
        seen.append(_memory())
    for what in seen[0]:
        start, middle, last = (memory[what] for memory in seen)
        report.add(what, f"{start:,} → {middle:,} → {last:,} MiB（後半 {last - middle:+,} MiB）")
    report.add("会話の回数", f"{turns} 回")


def _memory() -> dict[str, int]:
    return {
        "JARVIS": system.memory_of([psutil.Process()]),
        "Ollama": system.memory_of([*system.processes("ollama"), *_runners()]),
        "VOICEVOX": system.memory_of(system.processes("run")),
    }


class _Room:
    """JARVIS with a microphone that hears made-up speech and a loudspeaker that makes no sound."""

    def __init__(self, config: Config, voice: Voicevox, quick: OllamaModel, expert: OllamaModel) -> None:
        from .voice.stt import ReazonSpeech
        from .voice.vad import Endpointer, SileroVad

        self._speaker = Speaker(voice, _MuteLoudspeaker(), lambda error: None)
        self._core = Core(
            quick=QuickAI(quick, config.quick.timeout),
            expert=Expert(expert, max_tokens=150, timeout=config.expert.timeout),
            mouth=self._speaker,
            bus=EventBus(),
            progress_after=config.expert.progress_after,
        )
        self._listener = Listener(
            Endpointer(
                SileroVad(downloads.VAD.path, config.mic.sensitivity), end_silence=config.mic.end_silence
            ),
            ReazonSpeech(downloads.folder(), config.mic.threads),
            self._speaker,
            on_heard=self._heard,
            on_active=lambda on: None,
            busy=lambda: True,
            idle_after=0,
        )
        self._voice = voice
        self._speech: list[Samples] = []
        self._waited: dict[str, float] = {}
        self._jobs: list[asyncio.Task[None]] = []

    async def __aenter__(self) -> "_Room":
        self._listener.active = True
        self._jobs = [
            asyncio.create_task(self._speaker.run()),
            asyncio.create_task(self._listener.run(self._microphone())),
        ]
        return self

    async def __aexit__(self, *what: object) -> None:
        await self._core.stop()
        for job in self._jobs:
            job.cancel()
        await asyncio.gather(*self._jobs, return_exceptions=True)

    async def ask(self, text: str, until: str = "first reply") -> dict[str, float]:
        """Says something to JARVIS; gives the seconds until each reply began."""
        sound = _for_microphone(await self._voice.synthesize(text))
        while self._speaker.audible:
            await asyncio.sleep(0.05)
        self._waited = {}
        self._speech = [sound[at : at + MIC_BLOCK] for at in range(0, len(sound) - MIC_BLOCK, MIC_BLOCK)]
        limit = time.monotonic() + _LONGEST_WAIT
        while until not in self._waited and time.monotonic() < limit:
            await asyncio.sleep(0.02)
        # The rest of the answer would only take time.
        await self._core.stop()
        return self._waited

    async def _heard(self, text: str, stopped: float) -> None:
        await self._core.handle(text, by_voice=True, heard=stopped)
        if self._core.conversation.latest:
            self._waited = self._core.conversation.latest.waited

    async def _microphone(self) -> AsyncGenerator[Samples]:
        noise = np.random.default_rng(0)
        due = time.perf_counter()
        while True:
            due += MIC_BLOCK / MIC_RATE
            await asyncio.sleep(max(0, due - time.perf_counter()))
            silence = noise.normal(0, 0.0005, MIC_BLOCK).astype(np.float32)
            yield self._speech.pop(0) + silence if self._speech else silence


class _MuteLoudspeaker:
    def __init__(self) -> None:
        self._stopped = asyncio.Event()

    async def play(self, samples: Samples) -> None:
        self._stopped.clear()
        try:
            async with asyncio.timeout(len(samples) / SPEAKER_RATE):
                await self._stopped.wait()
        except TimeoutError:
            pass

    def stop(self) -> None:
        self._stopped.set()


class _Peak:
    """Watches how much GPU memory is in use."""

    def __init__(self) -> None:
        self.highest = 0

    async def __aenter__(self) -> "_Peak":
        self._watch = asyncio.create_task(self._look())
        return self

    async def __aexit__(self, *what: object) -> None:
        self._watch.cancel()

    async def _look(self) -> None:
        while now := await asyncio.to_thread(system.gpu):
            self.highest = max(self.highest, now.used)
            await asyncio.sleep(0.3)


def _for_microphone(sound: Samples) -> Samples:
    """The same sound at the sample rate of the microphone."""
    count = len(sound) * MIC_RATE // SPEAKER_RATE
    spectrum = np.fft.rfft(sound)[: count // 2 + 1]
    return (np.fft.irfft(spectrum, count) * count / len(sound)).astype(np.float32)


def _runners() -> list[psutil.Process]:
    """The processes in which Ollama keeps its models."""
    return system.processes("llama-server", "ollama_llama_server")


@contextmanager
def _cpu(group: list[psutil.Process]) -> Iterator[Callable[[], float]]:
    """Gives the share of the whole CPU that these processes used inside the block."""

    def used() -> float:
        return sum(sum(p.cpu_times()[:2]) for p in group if p.is_running())

    share = 0.0
    began, before = time.perf_counter(), used()
    yield lambda: share
    share = (used() - before) / (time.perf_counter() - began) / (psutil.cpu_count() or 1) * 100


async def _unload(model: OllamaModel) -> None:
    """Ollama only takes note of the wish, so this waits until the model is really gone."""
    await model.unload()
    end = time.monotonic() + 10
    while await model.resident() and time.monotonic() < end:
        await asyncio.sleep(0.1)


async def _timed(work: Awaitable[Any]) -> float:
    began = time.perf_counter()
    await work
    return time.perf_counter() - began


async def _first_and_whole(pieces: AsyncGenerator[str]) -> tuple[float, float]:
    """Seconds until the first piece of an answer and until all of it."""
    began = time.perf_counter()
    first = 0.0
    async with aclosing(pieces):
        async for _ in pieces:
            first = first or time.perf_counter() - began
    return first, time.perf_counter() - began


async def _drain(pieces: AsyncGenerator[str]) -> None:
    async for _ in pieces:
        pass
