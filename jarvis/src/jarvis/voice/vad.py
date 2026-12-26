"""Finds where an utterance begins and ends in the sound of the microphone."""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import sherpa_onnx

from .sound import MIC_BLOCK, MIC_RATE, Samples

_FRAME = MIC_BLOCK / MIC_RATE
# The detector reports silence only once it has lasted this long.
_VAD_DELAY = 0.1
# The model looks at the end of the previous block too.
_CONTEXT = 64


class SileroVad:
    """Tells speech from everything else, one block of 32 ms at a time."""

    def __init__(self, model: Path, sensitivity: float) -> None:
        silero = sherpa_onnx.SileroVadModelConfig(
            model=str(model),
            threshold=1 - sensitivity,
            min_silence_duration=_VAD_DELAY,
            min_speech_duration=_VAD_DELAY,
            window_size=MIC_BLOCK,
        )
        self._vad = sherpa_onnx.VadModel.create(
            sherpa_onnx.VadModelConfig(silero_vad=silero, sample_rate=MIC_RATE, num_threads=1)
        )
        self._tail = np.zeros(_CONTEXT, np.float32)

    def __call__(self, block: Samples) -> bool:
        window = np.concatenate([self._tail, block])
        self._tail = window[-_CONTEXT:]
        return bool(self._vad.is_speech(window))


@dataclass(frozen=True)
class Began:
    """The user started to talk."""


@dataclass(frozen=True)
class Paused:
    """The user has been silent for a moment. This may be the whole utterance, so it can be read already."""

    sound: Samples


@dataclass(frozen=True)
class Resumed:
    """The user went on talking, so what was read at the pause is not all of it."""


@dataclass(frozen=True)
class Ended:
    """The utterance is over. `silence` is how long ago the user stopped, in seconds."""

    sound: Samples
    silence: float


type Signal = Began | Paused | Resumed | Ended


class Endpointer:
    def __init__(
        self,
        is_speech: Callable[[Samples], bool],
        *,
        end_silence: float,
        pause: float = 0.25,
        lead_in: float = 0.5,
        longest: float = 25.0,
    ) -> None:
        self._is_speech = is_speech
        self._end_silence = end_silence
        self._pause = min(pause, end_silence)
        self._longest = longest
        self._before: deque[Samples] = deque(maxlen=round(lead_in / _FRAME))
        self._blocks: list[Samples] = []
        self._silence = 0.0
        self._paused = False
        self._patience = end_silence

    @property
    def in_speech(self) -> bool:
        return bool(self._blocks)

    def wait_longer(self, silence: float) -> None:
        """The utterance does not sound finished: only a longer silence ends it, unless more follows."""
        self._patience = max(self._patience, silence)

    def reset(self) -> None:
        self._before.clear()
        self._blocks = []
        self._silence, self._paused, self._patience = 0.0, False, self._end_silence

    def feed(self, block: Samples) -> Signal | None:
        speech = self._is_speech(block)
        if not self._blocks:
            self._before.append(block)
            if not speech:
                return None
            # The first sounds came before the detector was sure, so they are taken along.
            self._blocks = list(self._before)
            self._before.clear()
            return Began()
        self._blocks.append(block)
        if speech:
            resumed = self._paused
            self._silence, self._paused, self._patience = 0.0, False, self._end_silence
            if len(self._blocks) * _FRAME >= self._longest:
                return self._end()
            return Resumed() if resumed else None
        self._silence = self._silence + _FRAME if self._silence else _VAD_DELAY
        if self._silence >= self._patience:
            return self._end()
        if self._silence >= self._pause and not self._paused:
            self._paused = True
            return Paused(np.concatenate(self._blocks))
        return None

    def _end(self) -> Ended:
        ended = Ended(np.concatenate(self._blocks), self._silence)
        self.reset()
        return ended
