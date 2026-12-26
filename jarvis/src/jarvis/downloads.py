"""Files from the internet, fetched once and checked against known checksums."""

import asyncio
import hashlib
import shutil
import sys
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from . import config, services

_REAZON = (
    "https://huggingface.co/reazon-research/reazonspeech-k2-v2/resolve/"
    "291488c8151be24d7da4bf7af26e533fad96e407/"
)
_SILERO = "https://huggingface.co/istupakov/silero-vad-onnx/resolve/4eb445749f1adca3812a6a971e870c7d344d733d/"

type Progress = Callable[[int, int], None]


@dataclass(frozen=True)
class Download:
    url: str
    size: int
    sha256: str

    @property
    def name(self) -> str:
        return self.url.rsplit("/", 1)[1]

    @property
    def path(self) -> Path:
        return folder() / self.name

    @property
    def present(self) -> bool:
        """Whether the file is there in full. Its checksum was compared when it was fetched."""
        return self.path.is_file() and self.path.stat().st_size == self.size


VAD = Download(
    _SILERO + "silero_vad_16k_op15.onnx",
    1_250_932,
    "59892301a48e373121ff29ef512598b4e5ff7ebba1a461e05d490fb3c21b354b",
)
SPEECH_MODELS = (
    VAD,
    Download(
        _REAZON + "encoder-epoch-99-avg-1.int8.onnx",
        154_670_139,
        "2c7bd08a8a99f9ddd0d9e458456577b1f6279214e51426f114f9eced44c54e1d",
    ),
    Download(
        _REAZON + "decoder-epoch-99-avg-1.int8.onnx",
        2_959_337,
        "8f0bff94d38797b03b762634ed03211a8e303d06cc4603cdd0cf4199d6eb1485",
    ),
    Download(
        _REAZON + "joiner-epoch-99-avg-1.int8.onnx",
        2_696_970,
        "49cc7ea1d3d35a40a27442db5e89996da64bf0e683a903dce76e99e57a12e4de",
    ),
    Download(
        _REAZON + "tokens.txt",
        45_754,
        "2c3ac659818a48a0c04010e0593bbc4d7c8a24a054340b01131499c05fd52def",
    ),
)

# A .vvpp file is a ZIP file with the engine in it. The CPU version leaves the GPU to the expert.
VOICEVOX_ENGINE = Download(
    "https://github.com/VOICEVOX/voicevox_engine/releases/download/0.26.2/"
    "voicevox_engine-windows-cpu-0.26.2.vvpp",
    1_986_613_433,
    "82b65585a733afc8bc8fe48af998f0145af88936835ff6ce73dc7254ca74a5d2",
)

_TRIES = 5


class DownloadFailed(Exception):
    """The message says why, for the user."""


def folder() -> Path:
    return config.home() / "data" / "models"


def missing_speech_models() -> list[Download]:
    return [d for d in SPEECH_MODELS if not d.present]


async def fetch(download: Download, on_progress: Progress = lambda done, size: None) -> None:
    """Downloads one file. It gets its name only when it is complete and correct."""
    download.path.parent.mkdir(parents=True, exist_ok=True)
    unfinished = download.path.with_name(download.name + ".part")
    for left in reversed(range(_TRIES)):
        try:
            await _continue(download, unfinished, on_progress)
            break
        except httpx.TransportError as error:
            # What has arrived is kept: the next try goes on from there.
            if not left:
                raise DownloadFailed(
                    f"{download.name}: 通信が途切れました（{type(error).__name__}）"
                ) from error
            await asyncio.sleep(2)
        except httpx.HTTPError as error:
            raise DownloadFailed(f"{download.name}: {error}") from error
    if await asyncio.to_thread(_checksum, unfinished) != download.sha256:
        unfinished.unlink()
        raise DownloadFailed(f"{download.name}: 届いたファイルが正しくありません")
    unfinished.replace(download.path)


async def _continue(download: Download, file: Path, on_progress: Progress) -> None:
    done = _size(file)
    if done >= download.size:
        return
    headers = {"Range": f"bytes={done}-"} if done else {}
    async with (
        httpx.AsyncClient(follow_redirects=True, timeout=30) as http,
        http.stream("GET", download.url, headers=headers) as answer,
    ):
        answer.raise_for_status()
        if answer.status_code != 206:
            done = 0
        with file.open("ab" if done else "wb") as output:
            async for piece in answer.aiter_bytes(1 << 20):
                output.write(piece)
                done += len(piece)
                on_progress(done, download.size)


def _size(file: Path) -> int:
    return file.stat().st_size if file.exists() else 0


def _checksum(file: Path) -> str:
    with file.open("rb") as content:
        return hashlib.file_digest(content, "sha256").hexdigest()


async def fetch_voicevox(on_progress: Progress = lambda done, size: None) -> None:
    """Puts the VOICEVOX engine into its folder. Only Windows gets it this way."""
    if sys.platform != "win32":
        raise DownloadFailed("自動で入れられるのは Windows だけです。VOICEVOX を起動しておいてください。")
    await fetch(VOICEVOX_ENGINE, on_progress)
    await asyncio.to_thread(_unpack, VOICEVOX_ENGINE.path, services.engine_folder())


def _unpack(archive: Path, target: Path) -> None:
    unfinished = target.with_name(target.name + ".part")
    shutil.rmtree(unfinished, ignore_errors=True)
    with zipfile.ZipFile(archive) as content:
        content.extractall(unfinished)
    shutil.rmtree(target, ignore_errors=True)
    unfinished.replace(target)
    archive.unlink()
