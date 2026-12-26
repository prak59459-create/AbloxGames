"""Speech recognition: ReazonSpeech k2 v2, a Japanese model that is fast enough on the CPU."""

from pathlib import Path

import numpy as np
import sherpa_onnx

from .sound import MIC_RATE, Samples

# The model was trained on clips with silence around them and drops words at bare edges.
_EDGE = np.zeros(int(MIC_RATE * 0.5), np.float32)


class ReazonSpeech:
    def __init__(self, folder: Path, threads: int) -> None:
        self._recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(folder / "encoder-epoch-99-avg-1.int8.onnx"),
            decoder=str(folder / "decoder-epoch-99-avg-1.int8.onnx"),
            joiner=str(folder / "joiner-epoch-99-avg-1.int8.onnx"),
            tokens=str(folder / "tokens.txt"),
            num_threads=threads,
        )

    def transcribe(self, sound: Samples) -> str:
        stream = self._recognizer.create_stream()
        stream.accept_waveform(MIC_RATE, np.concatenate([_EDGE, sound, _EDGE]))
        self._recognizer.decode_stream(stream)
        return str(stream.result.text).strip()
