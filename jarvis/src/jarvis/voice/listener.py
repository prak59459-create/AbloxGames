"""Turns the sound of the microphone into utterances."""

import asyncio
import logging
import re
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, aclosing
from typing import Protocol

from ..core import instant
from .sound import Samples
from .vad import Began, Ended, Endpointer, Paused, Resumed

log = logging.getLogger(__name__)

# Particles and conjunctions that a Japanese sentence does not stop at. は and って are left out:
# 「明日の天気は」 is a whole question.
_UNFINISHED = re.compile(
    r"(を|が|に|へ|と|で|や|から|けど|けれど|ので|のに|とか|たら|なら|(?<![るたいなだ])の|えっと|えーと|あの|あと)$"
)
_UNFINISHED_SILENCE = 1.4


class SpeechToText(Protocol):
    def transcribe(self, sound: Samples) -> str: ...


class Room(Protocol):
    """What the listener needs to know about the mouth."""

    @property
    def audible(self) -> bool: ...

    def hold(self) -> AbstractContextManager[None]: ...


class Listener:
    """Hears one utterance after another while it is active.

    JARVIS would hear its own voice through the loudspeaker, so nothing is
    heard while it speaks.
    """

    def __init__(
        self,
        endpointer: Endpointer,
        stt: SpeechToText,
        room: Room,
        *,
        on_heard: Callable[[str, float], Awaitable[None]],
        on_active: Callable[[bool], None],
        busy: Callable[[], bool],
        idle_after: float,
    ) -> None:
        self._endpointer = endpointer
        self._stt = stt
        self._room = room
        self._on_heard = on_heard
        self._on_active = on_active
        self._busy = busy
        self._idle_after = idle_after
        self._active = False
        self._last_sound = 0.0
        self._draft: asyncio.Task[str] | None = None
        self._turn_to_speak: AbstractContextManager[None] | None = None
        self._reader = ThreadPoolExecutor(1, "stt")

    @property
    def active(self) -> bool:
        return self._active

    @active.setter
    def active(self, now: bool) -> None:
        if now is self._active:
            return
        self._active = now
        self._last_sound = time.monotonic()
        self._forget()
        self._on_active(now)

    async def run(self, frames: AsyncGenerator[Samples]) -> None:
        try:
            async with aclosing(frames):
                async for block in frames:
                    if self._active:
                        await self._hear(block)
        finally:
            self._forget()
            self._reader.shutdown(wait=False, cancel_futures=True)

    async def _hear(self, block: Samples) -> None:
        if self._room.audible:
            self._last_sound = time.monotonic()
            self._forget()
            return
        match self._endpointer.feed(block):
            case Began():
                # JARVIS does not start to speak while the user does.
                self._turn_to_speak = self._room.hold()
                self._turn_to_speak.__enter__()
            case Paused(sound):
                self._draft = asyncio.create_task(self._read_ahead(sound))
            case Resumed():
                self._drop_draft()
            case Ended(sound, silence):
                stopped = time.perf_counter() - silence
                text = await self._draft if self._draft else await self._transcribe(sound)
                if _is_speech(text):
                    # The first reply is on its way when this returns; only then may JARVIS speak again.
                    await self._on_heard(text, stopped)
                self._forget()
        if self._endpointer.in_speech or self._busy():
            self._last_sound = time.monotonic()
        elif self._idle_after and time.monotonic() - self._last_sound > self._idle_after:
            self.active = False

    async def _read_ahead(self, sound: Samples) -> str:
        """Reads what was said while it is still open whether the user has finished."""
        text = await self._transcribe(sound)
        if _UNFINISHED.search(text):
            self._endpointer.wait_longer(_UNFINISHED_SILENCE)
        return text

    async def _transcribe(self, sound: Samples) -> str:
        began = time.perf_counter()
        text = await asyncio.get_running_loop().run_in_executor(self._reader, self._stt.transcribe, sound)
        log.info("read %.1f s of speech in %.0f ms", len(sound) / 16000, (time.perf_counter() - began) * 1000)
        return text

    def _drop_draft(self) -> None:
        if self._draft:
            self._draft.cancel()
            self._draft = None

    def _forget(self) -> None:
        self._endpointer.reset()
        self._drop_draft()
        if self._turn_to_speak:
            self._turn_to_speak.__exit__(None, None, None)
            self._turn_to_speak = None


def _is_speech(text: str) -> bool:
    """False for a cough that was read as a letter, and for a mere 「えーっと」."""
    return len(text) > 1 and (bool(instant.tidy(text)) or instant.match(text) is not None)
