"""`jarvis doctor`: goes through everything JARVIS needs and says what is missing."""

import platform
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

from . import config as settings
from . import downloads, services, system
from .app import models
from .config import Config
from .core import instant
from .core.ollama import ModelError, client
from .voice.sound import AudioError
from .voice.tts import VoiceError, Voicevox

_SETUP = "setup.bat を実行してください。"
_SOUND = "Windows のサウンド設定を確認してください。jarvis.bat --text なら文字だけで使えます。"
_VC_RUNTIME = "https://aka.ms/vs/17/release/vc_redist.x64.exe を入れてください。"


@dataclass(frozen=True)
class Finding:
    what: str
    ok: bool
    detail: str
    advice: str = ""
    needed: bool = True


async def doctor(config: Config) -> bool:
    """Prints a line for everything; True if JARVIS can do all it should."""
    findings = [_computer(), _gpu(), _speech_models()]
    _show(findings)
    async with AsyncExitStack() as at_end:
        for check in (_ollama(at_end, config), _voicevox(at_end, config)):
            found = await check
            _show(found)
            findings += found
    sound = _sound(config)
    _show(sound)
    findings += sound
    missing = [f for f in findings if f.needed and not f.ok]
    print("\n足りないものがあります。" if missing else "\nすべてそろっています。")
    return not missing


def _show(findings: list[Finding]) -> None:
    for f in findings:
        mark = "OK" if f.ok else "NG" if f.needed else "--"
        print(f"[{mark}] {f.what}: {f.detail}", flush=True)
        if f.advice and not f.ok:
            print(f"     → {f.advice}", flush=True)


def _computer() -> Finding:
    detail = f"{system.summary()} / Python {platform.python_version()}"
    return Finding("パソコン", sys.maxsize > 2**32, detail, "64 ビット版の Windows が必要です。")


def _gpu() -> Finding:
    found = system.gpu()
    if not found:
        return Finding("GPU", False, "NVIDIA の GPU が見つかりません（本格処理が遅くなります）", needed=False)
    return Finding("GPU", True, f"{found.name} / VRAM {found.total} MiB / ドライバ {found.driver}")


def _speech_models() -> Finding:
    missing = downloads.missing_speech_models()
    detail = f"{len(missing)} 個のファイルが足りません" if missing else str(downloads.folder())
    return Finding("音声認識のモデル", not missing, detail, _SETUP)


async def _ollama(at_end: AsyncExitStack[Any], config: Config) -> list[Finding]:
    http = await at_end.enter_async_context(client(config.ollama_url))
    server = services.ollama(http)
    at_end.callback(server.close)
    if not await server.ensure():
        return [Finding("Ollama", False, "動いていません" if server.command else "入っていません", _SETUP)]
    findings = [Finding("Ollama", True, f"{await server.version()}（{config.ollama_url}）")]
    for what, model in zip(("即答用のモデル", "本格処理用のモデル"), models(http, config), strict=True):
        try:
            there = await model.installed()
        except ModelError as error:
            findings.append(Finding(what, False, str(error)))
            continue
        findings.append(Finding(what, there, model.name if there else f"{model.name} がありません", _SETUP))
    return findings


async def _voicevox(at_end: AsyncExitStack[Any], config: Config) -> list[Finding]:
    http = await at_end.enter_async_context(client(config.voice.url))
    engine = services.voicevox(http, config.voice.engine_path)
    at_end.callback(engine.close)
    if not await engine.ensure():
        return [Finding("VOICEVOX", False, "動いていません" if engine.command else "入っていません", _SETUP)]
    voice = Voicevox(http, config.voice, settings.home() / "data" / "voice")
    try:
        await voice.prepare()
    except VoiceError as error:
        return [Finding("VOICEVOX", False, str(error), "config.toml の [voice] を確認してください。")]
    unmade = voice.unmade(instant.fixed_phrases())
    detail = f"{await engine.version()} / {voice.name}"
    return [
        Finding("VOICEVOX", True, detail),
        Finding("定型の返事の声", not unmade, f"{unmade} 個がまだです" if unmade else "準備済み", _SETUP),
    ]


def _sound(config: Config) -> list[Finding]:
    findings = []
    try:
        from .voice.audio import Loudspeaker, Microphone

        for what, open_it in (
            ("マイク", lambda: Microphone(config.mic.device)),
            ("スピーカー", lambda: Loudspeaker(config.voice.device).close()),
        ):
            try:
                open_it()
                findings.append(Finding(what, True, "使えます"))
            except AudioError as error:
                findings.append(Finding(what, False, str(error), _SOUND))
    except OSError as error:
        findings.append(Finding("マイクとスピーカー", False, str(error)))
    try:
        from .voice.stt import ReazonSpeech

        if not downloads.missing_speech_models():
            ReazonSpeech(downloads.folder(), config.mic.threads)
            findings.append(Finding("音声認識", True, "動きます"))
    except (ImportError, RuntimeError) as error:
        findings.append(Finding("音声認識", False, str(error), _VC_RUNTIME))
    return findings
