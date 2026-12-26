"""Talks to Ollama, which runs both models: the quick one on the CPU, the expert on the GPU."""

import json
from collections.abc import AsyncGenerator, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

Message = dict[str, str]


class ModelError(Exception):
    """The model gave no usable answer."""


class ModelUnreachable(ModelError):
    """Ollama is not running, or stopped half way."""


class ModelMissing(ModelError):
    """Ollama is running, but this model has not been downloaded."""


@dataclass(frozen=True)
class Stats:
    """What Ollama measured about one answer."""

    prompt_tokens: int
    cached_tokens: int
    answer_tokens: int
    tokens_per_second: float
    load_seconds: float


@dataclass(frozen=True)
class Resident:
    """A model that is in memory right now, in bytes."""

    name: str
    size: int
    size_vram: int


def client(url: str) -> httpx.AsyncClient:
    """A client for a server on this computer.

    Proxies from the environment are for the internet, so they are left out.
    How long an answer may take is up to the caller; only connecting has a limit.
    """
    return httpx.AsyncClient(base_url=url, trust_env=False, timeout=httpx.Timeout(None, connect=2.0))


class OllamaModel:
    """One model with fixed options.

    The options stay the same for every request on purpose: Ollama loads the
    model again whenever they change.
    """

    def __init__(self, http: httpx.AsyncClient, name: str, options: dict[str, Any], keep_alive: str) -> None:
        self.name = name
        self.stats: Stats | None = None
        self._http = http
        self._options = options
        self._keep_alive = keep_alive

    async def load(self) -> None:
        """Puts the model into memory; quick when it is there already, and keeps it there longer."""
        await self._post({"messages": [], "stream": False})

    async def unload(self) -> None:
        await self._post({"messages": [], "stream": False, "keep_alive": 0})

    async def installed(self) -> bool:
        try:
            answer = await self._http.post("/api/show", json={"model": self.name}, timeout=10)
        except httpx.HTTPError as error:
            raise ModelUnreachable(f"{type(error).__name__}: {error}") from error
        return answer.is_success

    async def pull(self, on_progress: Callable[[int, int], None]) -> None:
        """Downloads the model. What is there already is not fetched again."""
        try:
            async with self._http.stream("POST", "/api/pull", json={"model": self.name}) as answer:
                if answer.is_error:
                    raise self._refused(answer.status_code, await answer.aread())
                async for line in answer.aiter_lines():
                    part = json.loads(line) if line.strip() else {}
                    if "error" in part:
                        raise ModelError(part["error"])
                    if part.get("total"):
                        on_progress(part.get("completed", 0), part["total"])
        except httpx.HTTPError as error:
            raise ModelUnreachable(f"{type(error).__name__}: {error}") from error

    async def resident(self) -> Resident | None:
        """Where the model is in memory; None if it is not loaded."""
        try:
            answer = await self._http.get("/api/ps", timeout=5)
            answer.raise_for_status()
        except httpx.HTTPError as error:
            raise ModelUnreachable(str(error)) from error
        for model in answer.json()["models"]:
            if model["name"] == self.name or model["name"] == f"{self.name}:latest":
                return Resident(model["name"], model["size"], model.get("size_vram", 0))
        return None

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        max_tokens: int,
        stop: Sequence[str] = (),
        on_delivered: Callable[[], None] | None = None,
    ) -> AsyncGenerator[str]:
        """The answer piece by piece. `on_delivered` is called once Ollama has the whole request."""

        async def trace(name: str, info: dict[str, Any]) -> None:
            if name == "http11.send_request_body.complete" and on_delivered:
                on_delivered()

        body = self._body(
            {
                "messages": list(messages),
                "stream": True,
                "think": False,
                "options": {**self._options, "num_predict": max_tokens, "stop": list(stop)},
            }
        )
        try:
            async with self._http.stream(
                "POST", "/api/chat", json=body, extensions={"trace": trace}
            ) as answer:
                if answer.is_error:
                    raise self._refused(answer.status_code, await answer.aread())
                async for line in answer.aiter_lines():
                    if not line.strip():
                        continue
                    part = json.loads(line)
                    if "error" in part:
                        raise ModelError(part["error"])
                    if piece := part.get("message", {}).get("content"):
                        yield piece
                    if part.get("done"):
                        self.stats = _stats(part)
                        return
        except httpx.HTTPError as error:
            raise ModelUnreachable(f"{type(error).__name__}: {error}") from error
        raise ModelUnreachable("the answer broke off")

    async def _post(self, extra: dict[str, Any]) -> None:
        try:
            answer = await self._http.post("/api/chat", json=self._body({"options": self._options, **extra}))
        except httpx.HTTPError as error:
            raise ModelUnreachable(f"{type(error).__name__}: {error}") from error
        if answer.is_error:
            raise self._refused(answer.status_code, answer.content)

    def _body(self, extra: dict[str, Any]) -> dict[str, Any]:
        return {"model": self.name, "keep_alive": self._keep_alive, **extra}

    def _refused(self, status: int, body: bytes) -> ModelError:
        try:
            reason = json.loads(body)["error"]
        except (ValueError, KeyError, TypeError):
            reason = body.decode(errors="replace")[:200]
        if status == 404:
            return ModelMissing(f"{self.name}: {reason}")
        return ModelError(f"{self.name}: {status} {reason}")


def _stats(end: dict[str, Any]) -> Stats:
    tokens, nanoseconds = end.get("eval_count", 0), end.get("eval_duration", 0)
    return Stats(
        prompt_tokens=end.get("prompt_eval_count", 0),
        cached_tokens=end.get("prompt_eval_cached_count", 0),
        answer_tokens=tokens,
        tokens_per_second=tokens / nanoseconds * 1e9 if nanoseconds else 0.0,
        load_seconds=end.get("load_duration", 0) / 1e9,
    )
