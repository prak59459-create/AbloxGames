"""Sound as the rest of JARVIS sees it: arrays of samples between -1 and 1, one channel."""

import numpy as np
import numpy.typing as npt

Samples = npt.NDArray[np.float32]

MIC_RATE = 16000
MIC_BLOCK = 512
SPEAKER_RATE = 24000


class AudioError(Exception):
    """No sound can be recorded or played; the message says why, for the user."""
