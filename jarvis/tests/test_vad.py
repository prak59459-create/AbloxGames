import numpy as np
import pytest

from jarvis.voice.sound import MIC_BLOCK, MIC_RATE
from jarvis.voice.vad import Began, Ended, Endpointer, Paused, Resumed, Signal

LOUD = np.ones(MIC_BLOCK, np.float32)
QUIET = np.zeros(MIC_BLOCK, np.float32)


def make(**options: float) -> Endpointer:
    return Endpointer(lambda block: bool(block[0]), **{"end_silence": 0.6, **options})


def feed(ears: Endpointer, *sounds: tuple[float, bool]) -> list[tuple[float, Signal]]:
    """Plays seconds of sound and silence; gives the signals and when they came."""
    signals, blocks = [], 0
    for seconds, loud in sounds:
        for _ in range(round(seconds * MIC_RATE / MIC_BLOCK)):
            blocks += 1
            if signal := ears.feed(LOUD if loud else QUIET):
                signals.append((blocks * MIC_BLOCK / MIC_RATE, signal))
    return signals


def kinds(signals: list[tuple[float, Signal]]) -> list[type]:
    return [type(signal) for _, signal in signals]


def test_one_utterance() -> None:
    signals = feed(make(), (1, False), (2, True), (1, False))
    assert kinds(signals) == [Began, Paused, Ended]
    ended_at, ended = signals[-1]
    assert isinstance(ended, Ended)
    assert ended_at == pytest.approx(3 + ended.silence - 0.1, abs=0.1)
    # What came just before the first loud block is part of it.
    assert len(ended.sound) / MIC_RATE == pytest.approx(0.5 + 2 + 0.5, abs=0.1)


def test_a_short_pause_does_not_end_it() -> None:
    signals = feed(make(), (1, True), (0.4, False), (1, True), (1, False))
    assert kinds(signals) == [Began, Paused, Resumed, Paused, Ended]
    paused, ended = signals[1][1], signals[-1][1]
    assert isinstance(paused, Paused)
    assert isinstance(ended, Ended)
    assert len(ended.sound) > len(paused.sound) * 1.8


def test_wait_longer() -> None:
    ears = make()
    assert kinds(feed(ears, (1, True), (0.3, False))) == [Began, Paused]
    ears.wait_longer(1.4)
    assert kinds(feed(ears, (0.8, False))) == []
    assert kinds(feed(ears, (0.5, False))) == [Ended]
    # That was for this utterance only.
    assert kinds(feed(ears, (1, True), (0.7, False))) == [Began, Paused, Ended]


def test_going_on_takes_the_extra_patience_back() -> None:
    ears = make()
    feed(ears, (1, True), (0.3, False))
    ears.wait_longer(1.4)
    assert kinds(feed(ears, (0.5, True), (0.7, False))) == [Resumed, Paused, Ended]


def test_endless_sound_is_cut() -> None:
    assert kinds(feed(make(longest=5), (11, True))) == [Began, Ended, Began, Ended, Began]


def test_silence_says_nothing() -> None:
    ears = make()
    assert feed(ears, (3, False)) == []
    assert not ears.in_speech


def test_reset_forgets() -> None:
    ears = make()
    feed(ears, (1, True))
    assert ears.in_speech
    ears.reset()
    assert not ears.in_speech
    assert feed(ears, (1, False)) == []
