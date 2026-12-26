import asyncio
from collections.abc import AsyncIterator

import numpy as np
import pytest

from jarvis.voice.sound import AudioError, Samples
from jarvis.voice.speaker import Speaker
from jarvis.voice.tts import VoiceError


class Voice:
    """Turns text into "sound" whose length is the length of the text."""

    def __init__(self) -> None:
        self.texts: dict[int, str] = {}
        self.asked: list[str] = []
        self.broken = False

    async def synthesize(self, text: str) -> Samples:
        self.asked.append(text)
        await asyncio.sleep(0)
        if self.broken:
            raise VoiceError("no engine")
        sound = np.zeros(len(text), np.float32)
        self.texts[id(sound)] = text
        self.keep = [*getattr(self, "keep", []), sound]
        return sound


class Player:
    def __init__(self, voice: Voice) -> None:
        self.voice = voice
        self.begun: list[str] = []
        self.finished: list[str] = []
        self.seconds = 0.0
        self.broken = False
        self._stop = asyncio.Event()

    async def play(self, samples: Samples) -> None:
        if self.broken:
            raise AudioError("no loudspeaker")
        text = self.voice.texts[id(samples)]
        self.begun.append(text)
        self._stop.clear()
        try:
            await asyncio.wait_for(self._stop.wait(), self.seconds)
        except TimeoutError:
            self.finished.append(text)

    def stop(self) -> None:
        self._stop.set()


class Stage:
    def __init__(self) -> None:
        self.voice = Voice()
        self.player = Player(self.voice)
        self.trouble: list[Exception] = []
        self.speaker = Speaker(self.voice, self.player, self.trouble.append)

    def say(self, *sentences: str, urgent: bool = True) -> None:
        reply = self.speaker.open(urgent=urgent)
        for sentence in sentences:
            reply.feed(sentence)
        reply.close()

    async def quiet(self) -> None:
        async with asyncio.timeout(2):
            while not self.speaker.idle:
                await asyncio.sleep(0.001)


@pytest.fixture
async def stage() -> AsyncIterator[Stage]:
    stage = Stage()
    running = asyncio.create_task(stage.speaker.run())
    yield stage
    running.cancel()


async def test_sentences_in_order(stage: Stage) -> None:
    stage.say("一。", "二。", "三。")
    stage.say("四。")
    await stage.quiet()
    assert stage.player.finished == ["一。", "二。", "三。", "四。"]


async def test_urgent_replies_go_first(stage: Stage) -> None:
    with stage.speaker.hold():
        stage.say("長い答え。", urgent=False)
        stage.say("はい。")
        await asyncio.sleep(0.01)
        assert stage.player.begun == []
        # The sound is made while it waits, so that it can start at once.
        assert sorted(stage.voice.asked) == ["はい。", "長い答え。"]
    await stage.quiet()
    assert stage.player.finished == ["はい。", "長い答え。"]


async def test_a_reply_is_read_while_it_is_still_being_written(stage: Stage) -> None:
    reply = stage.speaker.open(urgent=False)
    reply.feed("最初の文。")
    await asyncio.sleep(0.01)
    assert stage.player.finished == ["最初の文。"]
    assert not stage.speaker.idle
    reply.feed("次の文。")
    reply.close()
    await stage.quiet()
    assert stage.player.finished == ["最初の文。", "次の文。"]


async def test_interrupt_ends_only_what_is_being_read(stage: Stage) -> None:
    stage.player.seconds = 5
    stage.say("一。", "二。")
    stage.say("三。")
    await asyncio.sleep(0.01)
    stage.player.seconds = 0
    assert stage.speaker.interrupt()
    await stage.quiet()
    assert stage.player.begun == ["一。", "三。"]
    assert stage.player.finished == ["三。"]
    assert not stage.speaker.interrupt()


async def test_stop_drops_everything(stage: Stage) -> None:
    stage.player.seconds = 5
    stage.say("一。", "二。")
    stage.say("三。")
    stage.say("四。", urgent=False)
    await asyncio.sleep(0.01)
    stage.speaker.stop()
    await stage.quiet()
    assert stage.player.begun == ["一。"]
    # And it still works afterwards.
    stage.player.seconds = 0
    stage.say("五。")
    await stage.quiet()
    assert stage.player.finished == ["五。"]


async def test_stop_with_many_sentences_ready(stage: Stage) -> None:
    stage.player.seconds = 5
    stage.say(*[f"文{n}。" for n in range(20)])
    await asyncio.sleep(0.02)
    stage.speaker.stop()
    await stage.quiet()
    assert stage.player.begun == ["文0。"]


async def test_audible(stage: Stage) -> None:
    stage.player.seconds = 0.05
    assert not stage.speaker.audible
    stage.say("一。")
    await asyncio.sleep(0.02)
    assert stage.speaker.audible
    await stage.quiet()
    # The room still echoes.
    assert stage.speaker.audible
    await asyncio.sleep(0.35)
    assert not stage.speaker.audible


async def test_trouble_is_reported_and_passes(stage: Stage) -> None:
    stage.voice.broken = True
    stage.say("一。")
    await stage.quiet()
    stage.voice.broken, stage.player.broken = False, True
    stage.say("二。")
    await stage.quiet()
    stage.player.broken = False
    stage.say("三。")
    await stage.quiet()
    assert [str(e) for e in stage.trouble] == ["no engine", "no loudspeaker"]
    assert stage.player.finished == ["三。"]


async def test_on_start_comes_with_the_first_sound(stage: Stage) -> None:
    started: list[int] = []
    with stage.speaker.hold():
        reply = stage.speaker.open(urgent=True, on_start=lambda: started.append(len(stage.player.begun)))
        reply.feed("一。")
        reply.feed("二。")
        reply.close()
        await asyncio.sleep(0.01)
        assert started == []
    await stage.quiet()
    assert started == [0]
