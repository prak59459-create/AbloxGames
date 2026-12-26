import hashlib
import zipfile
from pathlib import Path

import pytest
from conftest import StubServer

from jarvis import downloads
from jarvis.downloads import Download, DownloadFailed, fetch

CONTENT = bytes(range(256)) * 20


def described(stub: StubServer, content: bytes = CONTENT) -> Download:
    return Download(f"{stub.url}/files/model.onnx", len(content), hashlib.sha256(content).hexdigest())


async def test_fetch(stub: StubServer, home: Path) -> None:
    stub.routes["GET /files/model.onnx"] = lambda query: CONTENT
    download = described(stub)
    assert not download.present
    seen: list[tuple[int, int]] = []
    await fetch(download, lambda done, size: seen.append((done, size)))
    assert download.present
    assert download.path == home / "data" / "models" / "model.onnx"
    assert download.path.read_bytes() == CONTENT
    assert seen[-1] == (len(CONTENT), len(CONTENT))


async def test_a_wrong_file_is_not_kept(stub: StubServer) -> None:
    stub.routes["GET /files/model.onnx"] = lambda query: CONTENT[::-1]
    download = described(stub)
    with pytest.raises(DownloadFailed, match="正しくありません"):
        await fetch(download)
    assert not download.present
    assert list(downloads.folder().iterdir()) == []


async def test_a_missing_file(stub: StubServer) -> None:
    with pytest.raises(DownloadFailed, match="404"):
        await fetch(described(stub))


async def test_goes_on_where_it_stopped(stub: StubServer) -> None:
    download = described(stub)
    downloads.folder().mkdir(parents=True)
    download.path.with_name("model.onnx.part").write_bytes(CONTENT[:1000])
    stub.routes["GET /files/model.onnx"] = lambda query: (206, CONTENT[1000:])
    await fetch(download)
    assert download.path.read_bytes() == CONTENT


async def test_starts_again_when_the_server_can_not_go_on(stub: StubServer) -> None:
    download = described(stub)
    downloads.folder().mkdir(parents=True)
    download.path.with_name("model.onnx.part").write_bytes(CONTENT[:1000])
    stub.routes["GET /files/model.onnx"] = lambda query: CONTENT
    await fetch(download)
    assert download.path.read_bytes() == CONTENT


def test_unpack_replaces_what_was_there(tmp_path: Path) -> None:
    archive, target = tmp_path / "engine.vvpp", tmp_path / "engine"
    target.mkdir()
    (target / "old.txt").touch()
    with zipfile.ZipFile(archive, "w") as content:
        content.writestr("run.exe", b"program")
        content.writestr("model/0.vvm", b"voice")
    downloads._unpack(archive, target)
    assert sorted(p.name for p in target.rglob("*")) == ["0.vvm", "model", "run.exe"]
    assert not archive.exists()


def test_what_is_missing(home: Path) -> None:
    assert downloads.missing_speech_models() == list(downloads.SPEECH_MODELS)
    downloads.folder().mkdir(parents=True)
    with downloads.VAD.path.open("wb") as file:
        file.truncate(downloads.VAD.size)
    assert downloads.VAD not in downloads.missing_speech_models()
