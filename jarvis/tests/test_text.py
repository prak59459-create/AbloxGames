import pytest

from jarvis.core.text import Segment, SentenceSplitter, speakable


def split(text: str, size: int = 1) -> list[Segment]:
    splitter = SentenceSplitter()
    done = []
    for at in range(0, len(text), size):
        done += splitter.feed(text[at : at + size])
    return done + splitter.flush()


@pytest.mark.parametrize("size", [1, 2, 3, 7, 1000])
def test_sentences(size: int) -> None:
    text = "はい、391です。計算は、17×23です！ よろしいですか？最後の行"
    assert [s.text for s in split(text, size)] == [
        "はい、391です。",
        "計算は、17×23です！",
        "よろしいですか？",
        "最後の行",
    ]


@pytest.mark.parametrize("size", [1, 5, 1000])
def test_code_comes_out_line_by_line(size: int) -> None:
    text = 'こちらです。\n```python\ndef f():\n    return "。"\n\nprint(1)\n```\n以上です。'
    assert split(text, size) == [
        Segment("こちらです。"),
        Segment("def f():", code=True),
        Segment('    return "。"', code=True),
        Segment("", code=True),
        Segment("print(1)", code=True),
        Segment("以上です。"),
    ]


def test_code_that_breaks_off() -> None:
    assert split("```\na = 1\nb =") == [Segment("a = 1", code=True), Segment("b =", code=True)]


def test_full_stop_inside_a_quotation() -> None:
    assert [s.text for s in split("彼は「はい。そうです。」と言いました。次です。")] == [
        "彼は「はい。そうです。」と言いました。",
        "次です。",
    ]


def test_a_bracket_that_is_never_closed_does_not_hold_everything_back() -> None:
    assert [s.text for s in split("「開いたまま。\n次の文。")] == ["「開いたまま。", "次の文。"]


def test_first_sentence_comes_at_once() -> None:
    splitter = SentenceSplitter()
    assert splitter.feed("結論から言うと、はいです") == []
    assert splitter.feed("。理由は") == [Segment("結論から言うと、はいです。")]


def test_endless_sentence_is_cut_at_a_comma() -> None:
    parts = [s.text for s in split("とても長い文が続いて、" * 30)]
    assert "".join(parts) == "とても長い文が続いて、" * 30
    assert all(len(part) <= 120 and part.endswith("、") for part in parts)


@pytest.mark.parametrize(
    ("written", "spoken"),
    [
        ("**結論**は`391`です。", "結論は391です。"),
        ("- 一つ目です。", "一つ目です。"),
        ("## 見出し", "見出し"),
        ("[公式サイト](https://example.com)を見てください。", "公式サイトを見てください。"),
        ("https://example.com/a?b=c を見てください。", "リンク を見てください。"),
        ("できました😊。", "できました。"),
        ("---", ""),
        ("。", ""),
        ("3 - 1 は 2 です。", "3 - 1 は 2 です。"),
    ],
)
def test_speakable(written: str, spoken: str) -> None:
    assert speakable(written) == spoken
