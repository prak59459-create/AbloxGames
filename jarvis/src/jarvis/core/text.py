"""Cuts a streamed answer into sentences, and turns written text into text to read aloud."""

import re
from dataclasses import dataclass

_END = re.compile(r"[。！？!?]+|\n")
_OPEN, _CLOSE = "「『（(", "」』）)"
_LONGEST = 120

_FENCE = "```"


@dataclass(frozen=True)
class Segment:
    text: str
    code: bool = False


class SentenceSplitter:
    """Takes an answer in pieces and gives back whole sentences as soon as they are complete.

    Code between ``` lines comes out line by line, marked as code.
    """

    def __init__(self) -> None:
        self._rest = ""
        self._in_code = False

    def feed(self, piece: str) -> list[Segment]:
        self._rest += piece
        return self._take()

    def flush(self) -> list[Segment]:
        done = self._take()
        rest, self._rest = self._rest, ""
        if self._in_code:
            if not rest.strip().startswith(_FENCE) and rest.strip():
                done.append(Segment(rest, code=True))
        elif rest.strip() and not rest.strip().startswith(_FENCE):
            done.append(Segment(rest.strip()))
        self._in_code = False
        return done

    def _take(self) -> list[Segment]:
        done: list[Segment] = []
        while True:
            if self._in_code or self._rest.lstrip().startswith(_FENCE):
                line, newline, after = self._rest.partition("\n")
                if self._in_code or line.strip():
                    if not newline:
                        return done
                    self._rest = after
                    if line.strip().startswith(_FENCE):
                        self._in_code = not self._in_code
                    else:
                        done.append(Segment(line, code=True))
                else:
                    self._rest = after
                continue
            cut = self._sentence_end()
            if cut is None:
                return done
            sentence, self._rest = self._rest[:cut].strip(), self._rest[cut:]
            if sentence:
                done.append(Segment(sentence))

    def _sentence_end(self) -> int | None:
        text = self._rest
        for end in _END.finditer(text):
            before = text[: end.end()]
            depth = sum(before.count(c) for c in _OPEN) - sum(before.count(c) for c in _CLOSE)
            # A full stop inside 「…」 belongs to the quotation. A bracket that is still open at the end
            # of the line was never meant to be closed.
            if depth <= 0 or end.group() == "\n":
                return end.end()
        if len(text) > _LONGEST:
            cut = max(text.rfind(c, 0, _LONGEST) for c in "、，, ")
            return cut + 1 if cut > 0 else _LONGEST
        return None


def cut(text: str) -> list[Segment]:
    """A text that is there in full, as sentences."""
    splitter = SentenceSplitter()
    return [*splitter.feed(text), *splitter.flush()]


_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_URL = re.compile(r"https?://[^\s、。）)」]+")
_LINE_MARK = re.compile(r"^\s*(?:#{1,6}\s+|[-*+•・]\s+|>\s*)")
_MARKS = re.compile(r"\*\*|__|\*|`|~~")
_RULE = re.compile(r"^[\s\-=*_|:]+$")
_EMOJI = re.compile("[\U0001f000-\U0001faff\u2600-\u27bf\ufe0f\u200d]")


def speakable(text: str) -> str:
    """The sentence without Markdown, web addresses and emoji; empty if nothing is left to say."""
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("リンク", text)
    text = _LINE_MARK.sub("", text)
    if _RULE.match(text):
        return ""
    text = _MARKS.sub("", text).replace("|", "、")
    text = _EMOJI.sub("", text)
    return text.strip() if re.search(r"\w", text) else ""
