import io
import json
import wave
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import numpy as np
import pytest
from conftest import StubServer

from jarvis.config import VoiceConfig
from jarvis.core.ollama import client
from jarvis.voice.tts import VoiceError, Voicevox

SPEAKERS = [
    {"name": "四国めたん", "styles": [{"name": "ノーマル", "id": 2, "type": "talk"}]},
    {
        "name": "青山龍星",
        "styles": [
            {"name": "歌", "id": 3013, "type": "frame_decode"},
            {"name": "ノーマル", "id": 13, "type": "talk"},
            {"name": "熱血", "id": 81, "type": "streaming_talk"},
        ],
    },
]


def wav(seconds: float = 0.1, rate: int = 24000) -> bytes:
    file = io.BytesIO()
    with wave.open(file, "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(rate)
        sound.writeframes((np.ones(int(seconds * rate)) * 16384).astype(np.int16).tobytes())
    return file.getvalue()


@pytest.fixture
def engine(stub: StubServer) -> StubServer:
    stub.routes |= {
        "GET /version": lambda query: "0.26.2",
        "GET /speakers": lambda query: json.dumps(SPEAKERS).encode(),
        "POST /initialize_speaker": lambda query: {},
        "POST /audio_query": lambda query: {"text": parse_qs(query)["text"][0], "speedScale": 1.0},
        "POST /synthesis": lambda query: wav(),
    }
    return stub


def made(engine: StubServer) -> list[Any]:
    return [request for path, request in engine.requests if path == "/synthesis"]


def only_file(folder: Path) -> Path:
    (file,) = folder.iterdir()
    return file


async def test_synthesize(engine: StubServer, tmp_path: Path) -> None:
    async with client(engine.url) as http:
        voice = Voicevox(http, VoiceConfig(url=engine.url, speed=1.2), tmp_path)
        await voice.prepare()
        sound = await voice.synthesize("こんにちは。")
        assert await voice.synthesize("こんにちは。") is sound
    assert sound.dtype == np.float32
    assert len(sound) == 2400
    assert sound[0] == pytest.approx(0.5)
    (query,) = made(engine)
    assert query["text"] == "こんにちは。"
    assert (query["speedScale"], query["outputSamplingRate"], query["outputStereo"]) == (1.2, 24000, False)
    assert all("speaker=13" in request for path, request in engine.requests if path == "/audio_query")


async def test_fixed_phrases_are_kept_on_disk(engine: StubServer, tmp_path: Path) -> None:
    phrases = ["はい。", "計算します。"]
    async with client(engine.url) as http:
        first = Voicevox(http, VoiceConfig(), tmp_path)
        await first.prepare()
        assert first.unmade(phrases) == 2
        await first.preload(phrases)
        assert first.unmade(phrases) == 0

        again = Voicevox(http, VoiceConfig(), tmp_path)
        await again.prepare()
        await again.preload(phrases)
        sound = await again.synthesize("はい。")
        assert np.allclose(sound, await first.synthesize("はい。"), atol=1e-4)
        assert len(made(engine)) == 2

        # Another speed is another voice.
        faster = Voicevox(http, VoiceConfig(speed=1.5), tmp_path)
        await faster.prepare()
        assert faster.unmade(phrases) == 2


async def test_a_damaged_file_is_made_again(engine: StubServer, tmp_path: Path) -> None:
    async with client(engine.url) as http:
        voice = Voicevox(http, VoiceConfig(), tmp_path)
        await voice.prepare()
        await voice.preload(["はい。"])
        file = only_file(tmp_path)
        file.write_bytes(b"RIFF")
        again = Voicevox(http, VoiceConfig(), tmp_path)
        await again.prepare()
        await again.preload(["はい。"])
        assert len(await again.synthesize("はい。")) == 2400
        assert file.stat().st_size > 2400


@pytest.mark.parametrize(
    ("config", "message"),
    [
        (VoiceConfig(speaker="だれか"), "四国めたん、青山龍星"),
        (VoiceConfig(style="ささやき"), "ノーマル、熱血"),
        (VoiceConfig(style="歌"), "ノーマル、熱血"),
    ],
)
async def test_a_voice_that_does_not_exist(
    engine: StubServer, tmp_path: Path, config: VoiceConfig, message: str
) -> None:
    async with client(engine.url) as http:
        with pytest.raises(VoiceError, match=message):
            await Voicevox(http, config, tmp_path).prepare()


async def test_engine_trouble(engine: StubServer, tmp_path: Path) -> None:
    async with client(engine.url) as http:
        voice = Voicevox(http, VoiceConfig(), tmp_path)
        await voice.prepare()
        engine.routes["POST /synthesis"] = lambda query: (500, {"detail": "broken"})
        with pytest.raises(VoiceError, match="500"):
            await voice.synthesize("だめ。")
        engine.routes["POST /synthesis"] = lambda query: wav(rate=48000)
        with pytest.raises(VoiceError, match="format"):
            await voice.synthesize("だめ。")
        engine.routes["POST /synthesis"] = lambda query: b"not a sound"
        with pytest.raises(VoiceError, match="WAV"):
            await voice.synthesize("だめ。")
