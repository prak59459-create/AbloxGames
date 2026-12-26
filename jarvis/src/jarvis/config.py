"""Settings: the defaults below, changed by config.toml."""

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, get_type_hints


class ConfigError(Exception):
    """config.toml can't be used; the message says why, for the user."""


@dataclass(frozen=True)
class QuickConfig:
    """The small model that stays in RAM and runs on the CPU."""

    model: str = "hf.co/mmnga/sarashina2.2-0.5b-instruct-v0.1-gguf:Q4_K_M"
    threads: int = 4
    context: int = 2048
    timeout: float = 1.5


@dataclass(frozen=True)
class ExpertConfig:
    """The big model on the GPU."""

    model: str = "qwen3.5:9b"
    context: int = 8192
    max_tokens: int = 1024
    temperature: float = 0.6
    keep_loaded: bool = True
    progress_after: float = 8.0
    timeout: float = 120.0


@dataclass(frozen=True)
class VoiceConfig:
    """Speech output (VOICEVOX)."""

    url: str = "http://127.0.0.1:50021"
    engine_path: str = ""
    speaker: str = "青山龍星"
    style: str = "ノーマル"
    speed: float = 1.1
    pitch: float = 0.0
    intonation: float = 1.0
    volume: float = 1.0
    device: str = ""


@dataclass(frozen=True)
class MicConfig:
    """Speech input."""

    device: str = ""
    threads: int = 4
    sensitivity: float = 0.5
    end_silence: float = 0.6
    idle_after: float = 60.0


@dataclass(frozen=True)
class Config:
    ollama_url: str = "http://127.0.0.1:11435"
    quick: QuickConfig = field(default_factory=QuickConfig)
    expert: ExpertConfig = field(default_factory=ExpertConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    mic: MicConfig = field(default_factory=MicConfig)


def home() -> Path:
    """The folder with config.toml and data/: the project folder, wherever JARVIS is started from."""
    if chosen := os.environ.get("JARVIS_HOME"):
        return Path(chosen)
    project = Path(__file__).resolve().parents[2]
    return project if (project / "pyproject.toml").exists() else Path.cwd()


def load(path: Path | None = None) -> Config:
    file = path or home() / "config.toml"
    if not file.exists():
        if path:
            raise ConfigError(f"設定ファイルがありません: {path}")
        return Config()
    try:
        # utf-8-sig: Windows Notepad can put a byte order mark in front.
        values = tomllib.loads(file.read_text(encoding="utf-8-sig"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"{file.name} を読めません: {error}") from error
    config = _build(Config, values, "")
    _check(config)
    return config


def _build[T](cls: type[T], values: dict[str, Any], where: str) -> T:
    hints = get_type_hints(cls)
    known = [f.name for f in fields(cls)]  # type: ignore[arg-type]
    made: dict[str, Any] = {}
    for key, value in values.items():
        name = f"{where}{key}"
        if key not in known:
            raise ConfigError(
                f"config.toml の {name} という項目はありません（使える項目: {', '.join(known)}）"
            )
        want = hints[key]
        if isinstance(value, dict) and hasattr(want, "__dataclass_fields__"):
            made[key] = _build(want, value, f"{name}.")
        elif want is float and isinstance(value, int) and not isinstance(value, bool):
            made[key] = float(value)
        elif type(value) is want:
            made[key] = value
        else:
            raise ConfigError(f"config.toml の {name} は{_KIND.get(want, '設定の集まり')}で書いてください")
    return cls(**made)


_KIND = {int: "整数", float: "数", str: '「"」で囲んだ文字', bool: " true か false "}


def _check(config: Config) -> None:
    limits: list[tuple[str, float, float, float]] = [
        ("quick.threads", config.quick.threads, 1, 64),
        ("quick.context", config.quick.context, 1024, 32768),
        ("quick.timeout", config.quick.timeout, 0.1, 30),
        ("expert.context", config.expert.context, 2048, 131072),
        ("expert.max_tokens", config.expert.max_tokens, 16, 32768),
        ("expert.temperature", config.expert.temperature, 0, 2),
        ("expert.progress_after", config.expert.progress_after, 1, 600),
        ("expert.timeout", config.expert.timeout, 5, 3600),
        ("voice.speed", config.voice.speed, 0.5, 2),
        ("voice.pitch", config.voice.pitch, -0.15, 0.15),
        ("voice.intonation", config.voice.intonation, 0, 2),
        ("voice.volume", config.voice.volume, 0, 2),
        ("mic.threads", config.mic.threads, 1, 64),
        ("mic.sensitivity", config.mic.sensitivity, 0.1, 0.9),
        ("mic.end_silence", config.mic.end_silence, 0.3, 3),
        ("mic.idle_after", config.mic.idle_after, 0, 86400),
    ]
    for name, value, low, high in limits:
        if not low <= value <= high:
            raise ConfigError(f"config.toml の {name} は {low:g} から {high:g} の間にしてください")
