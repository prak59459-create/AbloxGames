"""Quick AI: the small model in RAM that keeps the conversation going.

It returns a line of text or hands the utterance on. It has no tools and
never will: whatever acts on the world is decided elsewhere.
"""

import asyncio
import logging
import re
from collections.abc import AsyncGenerator
from contextlib import aclosing

from .ollama import Message, ModelError, OllamaModel

log = logging.getLogger(__name__)

_HAND_ON = "@"
_MOST_TOKENS = 24

_SYSTEM = f"""あなたは音声アシスタントJARVISの受付です。
雑談・ひとりごと・感想・相づちには、丁寧語の日本語で、15文字くらいの短い返事をします。手伝いの申し出はしません。
質問・依頼・調べもの・計算・作文・相談など、知識や作業が必要な発言には「{_HAND_ON}」とだけ返します。自分では答えません。"""

_EXAMPLES = [
    ("疲れたなあ", "お疲れさまです。少し休みましょう。"),
    ("日本の首都はどこ", _HAND_ON),
    ("今日は暑いね", "暑いですね。"),
    ("メールの返事を書いて", _HAND_ON),
    ("ゲームで勝った", "おめでとうございます。"),
    ("富士山の高さ", _HAND_ON),
    ("喉が渇いたな", "何か飲みたいですね。"),
    ("うん、わかった", "はい。"),
    ("明日の天気を調べて", _HAND_ON),
    ("足が痛い", "大丈夫ですか。無理なさらずに。"),
    ("晩ごはん何がいいかな", _HAND_ON),
    ("へえ、すごいね", "ありがとうございます。"),
    ("退屈だなあ", "のんびりできますね。"),
    ("英単語の問題を出して", _HAND_ON),
    ("寿司食べたい", "いいですね。おいしそうです。"),
    ("もう朝だね", "早いものですね。"),
    ("ギターの練習方法", _HAND_ON),
    ("じゃんけんで負けた", "次は勝てますよ。"),
]


class QuickAI:
    def __init__(self, model: OllamaModel, timeout: float) -> None:
        self.model = model
        self._timeout = timeout
        self._opening: list[Message] = [{"role": "system", "content": _SYSTEM}]
        for said, answer in _EXAMPLES:
            self._opening += [{"role": "user", "content": said}, {"role": "assistant", "content": answer}]

    def stream(self, text: str) -> AsyncGenerator[str]:
        """What the model makes of an utterance, unchecked."""
        messages = [*self._opening, {"role": "user", "content": text}]
        return self.model.stream(messages, max_tokens=_MOST_TOKENS, stop=["\n", "</s>"])

    async def reply(self, text: str) -> str | None:
        """A short reply to small talk, or None when the expert should take it."""
        said = ""
        try:
            async with asyncio.timeout(self._timeout):
                pieces = self.stream(text)
                async with aclosing(pieces):
                    async for piece in pieces:
                        said += piece
                        if _HAND_ON in said:
                            return None
        except TimeoutError:
            log.warning("the quick model took more than %.1f s", self._timeout)
            return None
        except ModelError as error:
            log.warning("the quick model is not available: %s", error)
            return None
        return _presentable(said, text)


_LONGEST = 35
_LONGEST_PAIR = 30

_SENTENCES = re.compile(r"[^。！？!?]+[。！？!?]+")
_FOREIGN = re.compile(r"[^\s\u3000-\u30ff\u3400-\u9fff\uff00-\uffef0-9A-Za-z!?.,%〜~ー]")
_WORD = re.compile(r"[A-Za-z]*[a-z][A-Za-z]*")
# Out of habit the model offers help that JARVIS may not be able to give.
_OFFER = re.compile("手伝|申し付け|お知らせください|気軽に|ましょうか")


def _presentable(said: str, heard: str) -> str | None:
    """The reply if it is fit to be said.

    A small model sometimes breaks off, echoes, or slips into another language.
    """
    sentences: list[str] = _SENTENCES.findall(said)
    if not sentences:
        return None
    reply = sentences[0].strip()
    if sentences[1:] and len(reply + sentences[1]) <= _LONGEST_PAIR and not _OFFER.search(sentences[1]):
        reply += sentences[1]
    known = heard.lower()
    if (
        len(reply) > _LONGEST
        or _FOREIGN.search(reply)
        or _OFFER.search(reply)
        or any(word.lower() not in known for word in _WORD.findall(reply))
        or re.sub(r"\W", "", reply) == re.sub(r"\W", "", heard)
    ):
        log.info("reply of the quick model not used: %r", said)
        return None
    return reply
