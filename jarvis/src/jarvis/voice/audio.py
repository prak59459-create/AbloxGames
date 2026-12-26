"""The microphone and the loudspeaker."""

import asyncio
import logging
import threading
from collections.abc import AsyncGenerator, Callable
from typing import Any

import numpy as np
import sounddevice as sd

from .sound import MIC_BLOCK, MIC_RATE, SPEAKER_RATE, AudioError, Samples

log = logging.getLogger(__name__)


def find_device(name: str, kind: str) -> int | None:
    """The number of the device whose name contains `name`; None for the one Windows uses by default."""
    if not name:
        return None
    devices: list[dict[str, Any]] = [d for d in sd.query_devices() if d[f"max_{kind}_channels"] > 0]
    found = [d for d in devices if name.lower() in d["name"].lower()]
    if not found:
        names = "、".join(dict.fromkeys(d["name"] for d in devices)) or "なし"
        raise AudioError(f"「{name}」という機器が見つかりません（使える機器: {names}）")
    # Windows lists each device once per driver type; the default type can do any sample rate.
    usual = sd.default.hostapi
    found.sort(key=lambda d: d["hostapi"] != usual)
    return int(found[0]["index"])


class Microphone:
    """Gives 16 kHz mono sound in blocks of 32 ms for as long as it is read."""

    _SILENT = 3.0
    _RETRY = 2.0

    def __init__(self, device: str = "", on_trouble: Callable[[str], None] = lambda text: None) -> None:
        self._device = find_device(device, "input")
        self._on_trouble = on_trouble
        try:
            sd.check_input_settings(device=self._device, samplerate=MIC_RATE, channels=1, dtype="float32")
        except (sd.PortAudioError, ValueError) as error:
            raise AudioError(f"マイクを使えません: {error}") from error

    async def frames(self) -> AsyncGenerator[Samples]:
        loop = asyncio.get_running_loop()
        told = False
        while True:
            blocks: asyncio.Queue[Samples] = asyncio.Queue()

            def take(
                data: Samples, count: int, when: Any, status: sd.CallbackFlags, blocks: Any = blocks
            ) -> None:
                if status:
                    log.debug("microphone: %s", status)
                loop.call_soon_threadsafe(blocks.put_nowait, data[:, 0].copy())

            try:
                with sd.InputStream(
                    device=self._device,
                    samplerate=MIC_RATE,
                    blocksize=MIC_BLOCK,
                    channels=1,
                    dtype="float32",
                    callback=take,
                ):
                    while True:
                        async with asyncio.timeout(self._SILENT):
                            block = await blocks.get()
                        told = False
                        yield block
            except (sd.PortAudioError, TimeoutError) as error:
                log.warning("microphone stopped: %r", error)
                if not told:
                    told = True
                    self._on_trouble(
                        "マイクの音が届きません。接続を確認してください（自動でつなぎ直します）。"
                    )
            await asyncio.sleep(self._RETRY)


class Loudspeaker:
    """Plays one sound at a time and can fall silent at once.

    The stream stays open between sounds: opening it anew takes longer than
    a short reply should have to wait.
    """

    _SLACK = 2.0

    def __init__(self, device: str = "") -> None:
        self._device = find_device(device, "output")
        self._lock = threading.Lock()
        self._sound = np.zeros(0, np.float32)
        self._at = 0
        self._over: Callable[[], None] | None = None
        self._stream = self._open()

    async def play(self, samples: Samples) -> None:
        loop = asyncio.get_running_loop()
        over = asyncio.Event()

        def finished() -> None:
            loop.call_soon_threadsafe(over.set)

        with self._lock:
            self._sound, self._at, self._over = samples, 0, finished
        try:
            async with asyncio.timeout(len(samples) / SPEAKER_RATE + self._SLACK):
                await over.wait()
        except TimeoutError as error:
            self._reopen()
            raise AudioError("スピーカーが応答しません。") from error
        finally:
            self.stop()

    def stop(self) -> None:
        with self._lock:
            self._sound, self._at = np.zeros(0, np.float32), 0
            over, self._over = self._over, None
        if over:
            over()

    def close(self) -> None:
        self.stop()
        self._stream.close()

    def _open(self) -> sd.OutputStream:
        try:
            stream = sd.OutputStream(
                device=self._device,
                samplerate=SPEAKER_RATE,
                channels=1,
                dtype="float32",
                latency="low",
                callback=self._fill,
            )
            stream.start()
        except (sd.PortAudioError, ValueError) as error:
            raise AudioError(f"スピーカーを使えません: {error}") from error
        return stream

    def _reopen(self) -> None:
        log.warning("the loudspeaker stopped; opening it again")
        try:
            self._stream.close()
            self._stream = self._open()
        except (sd.PortAudioError, AudioError) as error:
            log.warning("the loudspeaker is gone: %s", error)

    def _fill(self, out: Samples, count: int, when: Any, status: sd.CallbackFlags) -> None:
        """Called by the sound driver, in its own thread, whenever it needs the next few milliseconds."""
        with self._lock:
            part = self._sound[self._at : self._at + count]
            self._at += len(part)
            over = None
            if self._over and self._at >= len(self._sound):
                over, self._over = self._over, None
        out[: len(part), 0] = part
        out[len(part) :] = 0
        if over:
            over()
