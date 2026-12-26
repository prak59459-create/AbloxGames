"""The program as a whole, started the way the user starts it, with stand-ins for Ollama and VOICEVOX."""

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import StubServer

END = {"message": {"content": ""}, "done": True}


def said(*pieces: str) -> list[dict[str, Any]]:
    return [*({"message": {"content": piece}, "done": False} for piece in pieces), END]


def chat(request: dict[str, Any]) -> Any:
    if not request["messages"]:
        return {"done": True, "done_reason": "load"}
    asked = request["messages"][-1]["content"]
    if request["model"] == "small":
        return said("寒い", "ですね。") if "寒い" in asked else said("@")
    return [0.2, *said("391", "です。")]


@pytest.fixture
def ollama(stub: StubServer, home: Path) -> StubServer:
    stub.routes |= {
        "GET /api/version": lambda query: {"version": "0.40.26"},
        "GET /api/ps": lambda query: {"models": []},
        "POST /api/chat": chat,
        "POST /api/show": lambda request: {} if request["model"] == "small" else (404, {"error": "none"}),
    }
    (home / "config.toml").write_text(
        f'ollama_url = "{stub.url}"\n[quick]\nmodel = "small"\ntimeout = 10\n[expert]\nmodel = "big"\n'
        '[voice]\nurl = "http://127.0.0.1:9"\n',
        encoding="utf-8",
    )
    return stub


def run(home: Path, *arguments: str, typed: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "jarvis", *arguments],
        input=typed,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        env={**os.environ, "JARVIS_HOME": str(home), "PYTHONUTF8": "1", "LOCALAPPDATA": str(home)},
    )


def test_a_typed_conversation(ollama: StubServer, home: Path) -> None:
    done = run(home, "--text", typed="おはよう\n今日は寒いね\n17かける23は？\n")
    assert done.stderr == ""
    assert done.returncode == 0
    lines = done.stdout.splitlines()
    for line in (
        "JARVIS  起動しました。ご用件をどうぞ。",
        "あなた  おはよう",
        "JARVIS  おはようございます。",
        "JARVIS  寒いですね。",
        "JARVIS  計算します。",
        "JARVIS  391です。",
    ):
        assert line in lines
    assert lines.index("JARVIS  計算します。") < lines.index("JARVIS  391です。")

    requests = [request for path, request in ollama.requests if path == "/api/chat"]
    # The first thing is to load the quick model; the last is to give the memory back.
    assert (requests[0]["model"], requests[0]["messages"]) == ("small", [])
    assert {r["model"] for r in requests if r["keep_alive"] == 0} == {"small", "big"}
    assert all(r["options"]["num_gpu"] == 0 for r in requests if r["model"] == "small")
    assert "first reply after" in (home / "data" / "logs" / "jarvis.log").read_text(encoding="utf-8")


def test_without_ollama_it_still_starts_and_says_why(home: Path) -> None:
    (home / "config.toml").write_text('ollama_url = "http://127.0.0.1:9"\n', encoding="utf-8")
    environment = {
        **os.environ,
        "JARVIS_HOME": str(home),
        "PYTHONUTF8": "1",
        "LOCALAPPDATA": str(home),
        "PATH": "",
    }
    done = subprocess.run(
        [sys.executable, "-m", "jarvis", "--text"],
        input="おはよう\n17かける23は？\n",
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        env=environment,
    )
    assert done.returncode == 0
    assert "[!] Ollama が入っていません。setup.bat を実行してください。" in done.stdout
    assert "JARVIS  おはようございます。" in done.stdout
    # Nothing was started, so nothing may be promised.
    assert "計算します。" not in done.stdout
    assert "考えるためのモデルにつながりませんでした。" in done.stdout


def test_a_mistake_in_the_settings_is_explained(home: Path) -> None:
    (home / "config.toml").write_text("[quick]\nthreads = 0\n", encoding="utf-8")
    done = run(home, "--text")
    assert done.returncode == 1
    assert "quick.threads は 1 から 64" in done.stderr
    assert "Traceback" not in done.stderr


def test_doctor_names_what_is_missing(ollama: StubServer, home: Path) -> None:
    done = run(home, "doctor")
    assert done.returncode == 1
    assert "[OK] Ollama: 0.40.26" in done.stdout
    assert "[OK] 即答用のモデル: small" in done.stdout
    assert "[NG] 本格処理用のモデル: big がありません" in done.stdout
    assert "[NG] VOICEVOX: 入っていません" in done.stdout
    assert "[NG] 音声認識のモデル" in done.stdout
    assert "Traceback" not in done.stderr
