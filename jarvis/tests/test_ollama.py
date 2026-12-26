import asyncio
import socket
from contextlib import aclosing
from typing import Any

import pytest
from conftest import StubServer

from jarvis.core.ollama import ModelError, ModelMissing, ModelUnreachable, OllamaModel, client

OPTIONS = {"num_gpu": 0, "num_ctx": 2048}


def said(text: str) -> dict[str, Any]:
    return {"message": {"role": "assistant", "content": text}, "done": False}


END = {
    "message": {"content": ""},
    "done": True,
    "prompt_eval_count": 200,
    "prompt_eval_cached_count": 190,
    "eval_count": 30,
    "eval_duration": 500_000_000,
    "load_duration": 1_000_000,
}


async def test_stream(stub: StubServer) -> None:
    stub.routes["POST /api/chat"] = lambda request: [said("はい、"), said("391です。"), END]
    async with client(stub.url) as http:
        model = OllamaModel(http, "small", OPTIONS, "30m")
        pieces = [
            p async for p in model.stream([{"role": "user", "content": "?"}], max_tokens=24, stop=["\n"])
        ]
    assert pieces == ["はい、", "391です。"]
    assert model.stats
    assert model.stats.cached_tokens == 190
    assert model.stats.tokens_per_second == pytest.approx(60)
    _, request = stub.requests[0]
    assert request["model"] == "small"
    assert request["keep_alive"] == "30m"
    assert request["think"] is False
    assert request["options"] == {**OPTIONS, "num_predict": 24, "stop": ["\n"]}


async def test_delivered_is_reported_before_the_first_word(stub: StubServer) -> None:
    stub.routes["POST /api/chat"] = lambda request: [0.3, said("やっと"), END]
    order: list[str] = []
    async with client(stub.url) as http:
        model = OllamaModel(http, "big", {}, "30m")
        pieces = model.stream([], max_tokens=10, on_delivered=lambda: order.append("delivered"))
        first = asyncio.ensure_future(anext(pieces))
        await asyncio.sleep(0.15)
        assert order == ["delivered"]
        assert not first.done()
        assert await first == "やっと"
        await pieces.aclose()


async def test_not_delivered_when_nobody_listens() -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{unused.getsockname()[1]}"
        delivered: list[bool] = []
        async with client(url) as http:
            model = OllamaModel(http, "big", {}, "30m")
            with pytest.raises(ModelUnreachable):
                await anext(model.stream([], max_tokens=10, on_delivered=lambda: delivered.append(True)))
            assert not delivered
            with pytest.raises(ModelUnreachable):
                await model.load()


async def test_errors(stub: StubServer) -> None:
    async with client(stub.url) as http:
        model = OllamaModel(http, "big", {}, "30m")

        stub.routes["POST /api/chat"] = lambda request: (404, {"error": 'model "big" not found'})
        with pytest.raises(ModelMissing, match="not found"):
            await anext(model.stream([], max_tokens=10))
        with pytest.raises(ModelMissing):
            await model.load()

        stub.routes["POST /api/chat"] = lambda request: (500, {"error": "not enough memory"})
        with pytest.raises(ModelError, match="not enough memory"):
            await anext(model.stream([], max_tokens=10))

        stub.routes["POST /api/chat"] = lambda request: [said("途中"), {"error": "it crashed"}]
        async with aclosing(model.stream([], max_tokens=10)) as pieces:
            assert await anext(pieces) == "途中"
            with pytest.raises(ModelError, match="it crashed"):
                await anext(pieces)

        stub.routes["POST /api/chat"] = lambda request: [said("途中")]
        async with aclosing(model.stream([], max_tokens=10)) as pieces:
            assert await anext(pieces) == "途中"
            with pytest.raises(ModelUnreachable):
                await anext(pieces)


async def test_load_uses_the_same_options_as_the_answers(stub: StubServer) -> None:
    """Otherwise Ollama would load the model a second time for the first answer."""
    stub.routes["POST /api/chat"] = lambda request: {"done": True, "done_reason": "load"}
    async with client(stub.url) as http:
        model = OllamaModel(http, "small", OPTIONS, "30m")
        await model.load()
        await model.unload()
    (_, load), (_, unload) = stub.requests
    assert load["options"] == OPTIONS
    assert (load["messages"], load["keep_alive"]) == ([], "30m")
    assert unload["keep_alive"] == 0


async def test_resident_and_installed(stub: StubServer) -> None:
    stub.routes["GET /api/ps"] = lambda query: {
        "models": [{"name": "big:latest", "size": 100, "size_vram": 80}]
    }
    stub.routes["POST /api/show"] = lambda request: (
        {} if request["model"] == "big" else (404, {"error": "no"})
    )
    async with client(stub.url) as http:
        big, small = OllamaModel(http, "big", {}, "5m"), OllamaModel(http, "small", {}, "5m")
        found = await big.resident()
        assert found
        assert (found.size, found.size_vram) == (100, 80)
        assert await small.resident() is None
        assert await big.installed()
        assert not await small.installed()


async def test_pull(stub: StubServer) -> None:
    stub.routes["POST /api/pull"] = lambda request: [
        {"status": "pulling manifest"},
        {"status": "pulling abc", "digest": "abc", "total": 100},
        {"status": "pulling abc", "digest": "abc", "total": 100, "completed": 100},
        {"status": "success"},
    ]
    seen: list[tuple[int, int]] = []
    async with client(stub.url) as http:
        model = OllamaModel(http, "big", {}, "5m")
        await model.pull(lambda done, size: seen.append((done, size)))
        assert seen == [(0, 100), (100, 100)]
        stub.routes["POST /api/pull"] = lambda request: [{"error": "file does not exist"}]
        with pytest.raises(ModelError, match="does not exist"):
            await model.pull(lambda done, size: None)
