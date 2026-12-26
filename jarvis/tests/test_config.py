import re
import tomllib
from dataclasses import asdict
from pathlib import Path

import pytest

from jarvis.config import Config, ConfigError, load

PROJECT = Path(__file__).parents[1]


def test_defaults_without_a_file() -> None:
    assert load() == Config()


def test_values_from_the_file(home: Path) -> None:
    (home / "config.toml").write_text(
        '\ufeff[quick]\nthreads = 6\n\n[voice]\nspeaker = "四国めたん"\nspeed = 1\n', encoding="utf-8"
    )
    config = load()
    assert config.quick.threads == 6
    assert (config.voice.speaker, config.voice.speed) == ("四国めたん", 1.0)
    assert config.expert == Config().expert


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[quick]\nthread = 4", r"quick\.thread という項目はありません"),
        ("[qick]\nthreads = 4", "qick という項目はありません"),
        ('[quick]\nthreads = "4"', "quick.threads は整数"),
        ("[quick]\nthreads = 4.5", "quick.threads は整数"),
        ("[quick]\nthreads = true", "quick.threads は整数"),
        ("[quick]\nthreads = 0", "1 から 64"),
        ("[voice]\nspeed = 9", "0.5 から 2"),
        ("[expert]\nkeep_loaded = 1", "true か false"),
        ("quick = 1", "quick は設定の集まり"),
        ("[voice]\nspeaker = 1", 'voice.speaker は「"」で囲んだ文字'),
        ("[quick\n", "読めません"),
    ],
)
def test_mistakes_are_explained(home: Path, text: str, message: str) -> None:
    (home / "config.toml").write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load()


def test_a_file_that_was_asked_for_must_exist(home: Path) -> None:
    with pytest.raises(ConfigError, match="ありません"):
        load(home / "other.toml")


def test_the_example_shows_every_setting_with_its_default() -> None:
    example = (PROJECT / "config.example.toml").read_text(encoding="utf-8")
    assert tomllib.loads(example) == {name: {} for name in ("quick", "expert", "voice", "mic")}
    switched_on = re.sub(r"^# (\w+ = )", r"\1", example, flags=re.MULTILINE)
    assert tomllib.loads(switched_on) == asdict(Config())
