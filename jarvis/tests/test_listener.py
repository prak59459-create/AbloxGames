"""The listener with a scripted microphone: 1 is speech, 0 is silence, one block is 32 ms."""

import asyncio
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager

import numpy as np
import pytest

from jarvis.voice.listener import Listener
from jarvis.voice.sound import MIC_BLOCK, MIC_RATE, Samples
from jarvis.voice.vad import Endpointer

SECOND = round(MIC_RATE / MIC_BLOCK)


class Room:
    def __init__(self) -> None:
        self.audible = False
        self.held = 0

    @contextmanager
    def hold(self) -> Iterator[None]:
        self.held += 1
        yield
        self.held -= 1


class Recognizer:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.read: list[float] = []

    def transcribe(self, sound: Samples) -> str:
        self.read.append(len(sound) / MIC_RATE)
        return self.texts.pop(0)


class Ear:
    def __init__(self, idle_after: float = 0) -> None:
        self.room, self.stt = Room(), Recognizer()
        self.heard: list[str] = []
        self.states: list[bool] = []
        self.held_while_answering: list[int] = []
        self.busy = False
        self.listener = Listener(
            Endpointer(lambda block: bool(block[0]), end_silence=0.6),
            self.stt,
            self.room,
            on_heard=self._answer,
            on_active=self.states.append,
            busy=lambda: self.busy,
            idle_after=idle_after,
        )
        self.listener.active = True

    async def _answer(self, text: str, stopped: float) -> None:
        self.heard.append(text)
        self.held_while_answering.append(self.room.held)

    async def hear(self, *sounds: tuple[float, int], pause: float = 0.0) -> None:
        async def microphone() -> AsyncGenerator[Samples]:
            for seconds, loud in sounds:
                for _ in range(round(seconds * SECOND)):
                    # Lets the recogniser, which works in its own thread, come back in between.
                    await asyncio.sleep(pause)
                    yield np.full(MIC_BLOCK, loud, np.float32)

        await self.listener.run(microphone())


async def test_an_utterance_is_heard() -> None:
    ear = Ear()
    ear.stt.texts = ["今日は寒いね"]
    await ear.hear((0.5, 0), (1, 1), (1, 0))
    assert ear.heard == ["今日は寒いね"]
    # It was read once, at the first pause, and not again at the end.
    assert len(ear.stt.read) == 1
    # JARVIS keeps quiet from the first word until the reply is under way.
    assert ear.held_while_answering == [1]
    assert ear.room.held == 0


async def test_what_follows_a_pause_is_read_anew() -> None:
    ear = Ear()
    ear.stt.texts = ["明日の", "明日の予定を教えて"]
    await ear.hear((1, 1), (0.4, 0), (1, 1), (1, 0), pause=0.001)
    assert ear.heard == ["明日の予定を教えて"]
    assert ear.stt.read[1] > ear.stt.read[0] + 1


async def test_an_unfinished_sentence_gets_more_time() -> None:
    ear = Ear()
    ear.stt.texts = ["明日の予定を", "明日の予定を教えて"]
    await ear.hear((1, 1), (1, 0), (1, 1), (1, 0), pause=0.002)
    assert ear.heard == ["明日の予定を教えて"]


@pytest.mark.parametrize("text", ["", "あ", "えーっと", "。"])
async def test_noise_is_not_answered(text: str) -> None:
    ear = Ear()
    ear.stt.texts = [text]
    await ear.hear((0.3, 1), (1, 0))
    assert ear.heard == []
    assert ear.room.held == 0


async def test_jarvis_does_not_hear_itself() -> None:
    ear = Ear()
    ear.room.audible = True
    await ear.hear((2, 1), (1, 0))
    assert ear.heard == []
    assert ear.stt.read == []


async def test_deaf_while_inactive() -> None:
    ear = Ear()
    ear.listener.active = False
    await ear.hear((1, 1), (1, 0))
    assert ear.heard == []
    assert ear.states == [True, False]


async def test_goes_to_sleep_when_nobody_speaks() -> None:
    ear = Ear(idle_after=0.05)
    await ear.hear((0.5, 0), pause=0.01)
    assert not ear.listener.active


async def test_stays_awake_while_jarvis_works() -> None:
    ear = Ear(idle_after=0.05)
    ear.busy = True
    await ear.hear((0.5, 0), pause=0.01)
    assert ear.listener.active


async def test_switching_off_in_mid_sentence_lets_jarvis_speak_again() -> None:
    ear = Ear()
    await ear.hear((1, 1))
    ear = Ear()

    async def switch_off() -> None:
        await asyncio.sleep(0.02)
        assert ear.room.held == 1
        ear.listener.active = False

    await asyncio.gather(ear.hear((1, 1), pause=0.005), switch_off())
    assert ear.room.held == 0
