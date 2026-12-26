"""A real spoken conversation: the real program, models, engine and sound devices.

It needs everything `jarvis setup` installs, and a sound card whose output
leads back into its microphone (a virtual cable). What JARVIS says comes back
to its own microphone too, just as it does in a room.

    uv run pytest e2e
"""

import json
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator

import numpy as np
import pytest
import sounddevice as sd

from jarvis import config
from jarvis.core import instant
from jarvis.core.instant import Work

SETTINGS = config.load()
# Not the voice of JARVIS, so that the two can be told apart when listening in.
_USER_VOICE = 2


def ask(url: str, body: object = None, **parameters: object) -> bytes:
    request = urllib.request.Request(
        f"{url}?{urllib.parse.urlencode(parameters)}",
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with direct.open(request, timeout=60) as answer:
        return bytes(answer.read())


def say(text: str) -> None:
    """Says something out loud, in a voice made by VOICEVOX."""
    query = json.loads(ask(f"{SETTINGS.voice.url}/audio_query", {}, text=text, speaker=_USER_VOICE))
    query |= {"outputSamplingRate": 24000, "outputStereo": False}
    sound = ask(f"{SETTINGS.voice.url}/synthesis", query, speaker=_USER_VOICE)
    sd.play(np.frombuffer(sound[44:], np.int16).astype(np.float32) / 32768, 24000)
    sd.wait()


class Program:
    def __init__(self) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-m", "jarvis"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            env={**os.environ, "PYTHONUTF8": "1"},
        )
        self._lines: queue.Queue[str] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.process.stdout
        for line in self.process.stdout:
            print(f"{time.strftime('%X')} {line}", end="", flush=True)
            self._lines.put(line.rstrip("\n"))

    def type(self, text: str) -> None:
        assert self.process.stdin
        self.process.stdin.write(text + "\n")
        self.process.stdin.flush()

    def expect(self, what: str, wanted: Callable[[str], bool], seconds: float) -> str:
        end = time.monotonic() + seconds
        seen: list[str] = []
        while time.monotonic() < end:
            try:
                seen.append(self._lines.get(timeout=0.2))
            except queue.Empty:
                assert self.process.poll() is None, f"JARVIS ended before {what}"
                continue
            if wanted(seen[-1]):
                return seen[-1]
        raise AssertionError(f"{what} did not come; instead: {seen}")


@pytest.fixture
def jarvis() -> Iterator[Program]:
    program = Program()
    yield program
    program.process.kill()


def test_a_spoken_conversation(jarvis: Program) -> None:
    jarvis.expect("the microphone", lambda line: line == "マイク: オン", 180)
    time.sleep(5)  # the greeting, which it must not take for the user

    say("おはよう")
    jarvis.expect("what was heard", lambda line: line == "あなた  おはよう", 15)
    jarvis.expect("the fixed reply", lambda line: line == "JARVIS  おはようございます。", 5)
    time.sleep(4)

    say("富士山の高さを教えて")
    jarvis.expect("the question", lambda line: line.startswith("あなた  富士山の高さ"), 15)
    first = jarvis.expect("the first reply", lambda line: line.startswith("JARVIS  "), 10)
    assert first.removeprefix("JARVIS  ") in instant._STARTING[Work.EXPLAIN]
    jarvis.expect("the answer", lambda line: line.startswith("JARVIS  "), 120)

    # Typing works at the same time as speaking.
    jarvis.type("/stop")
    jarvis.type("ありがとう")
    jarvis.expect("the reply to what was typed", lambda line: line == "JARVIS  どういたしまして。", 10)
    jarvis.type("/quit")
    assert jarvis.process.wait(timeout=30) == 0
