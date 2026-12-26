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

_SYSTEM = f"""あなたは音声アシスタントJARVISです。
雑談・ひとりごと・感想には、相手の気持ちに合わせて、丁寧語の日本語で、15文字くらいの短い返事をします。手伝いの申し出はしません。
困りごとの解決や、知識・作業が必要な発言には「{_HAND_ON}」とだけ返します。"""

_EXAMPLES = [
    ("疲れたなあ", "お疲れさまです。少し休みましょう。"),
    ("洗濯機が動かない", _HAND_ON),
    ("今日は暑いね", "暑いですね。"),
    ("ゲームで勝った", "おめでとうございます。"),
    ("財布をなくした", "それは困りましたね。"),
    ("喉が渇いたな", "何か飲みたいですね。"),
    ("足が痛い", "大丈夫ですか。無理なさらずに。"),
    ("退屈だなあ", "のんびりできますね。"),
    ("寝坊した", "それは大変でしたね。"),
    ("寿司食べたい", "いいですね。おいしそうです。"),
    ("英語の宿題が進まない", _HAND_ON),
    ("もう朝だね", "早いものですね。"),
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
_WORD = re.compile(r"[A-Za-z]{2,}")
# 「困ったです」, which it is fond of, is not Japanese.
_SLIP = re.compile(r"(?<!か)ったです")
# Out of habit the model offers help that JARVIS may not be able to give, or returns thanks that nobody gave.
_OFFER = re.compile("手伝|申し付け|お知らせください|気軽に|ましょうか|どういたしまして")
# It must never sound as if something were done: 「了解しました。温度を下げますね。」, 「消しました。」
_CLAIM = re.compile(
    r"^はい|了解|承知|かしこまり|任せ|を[^。！？!?]*(ます|ました)[ねよ]*[。！!]|(?<!ござい)(?<!よくでき)ました[。！!]"
    r"|(消し|つけ|付け|下げ|上げ|開け|閉め|かけ|止め|流し|変え|送り|調べ|探し|起こし|知らせし|設定し|予約し|再生し)ます"
    r"|電気|照明|ライト|エアコン|暖房|冷房|カーテン|テレビ|音楽|アラーム|タイマー|玄関"
)
_POLITE = re.compile("です|ます|ません|ました|でしょう|ましょう|ください|ございま|なさらず|お大事|お疲れ")


def _presentable(said: str, heard: str) -> str | None:
    """The reply if it is fit to be said.

    A small model sometimes breaks off, echoes, or slips into another language.
    """
    sentences: list[str] = _SENTENCES.findall(said)
    if not sentences:
        return None
    reply = sentences[0].strip()
    if sentences[1:]:
        more = sentences[1]
        if len(reply + more) <= _LONGEST_PAIR and _POLITE.search(more) and not _OFFER.search(more):
            reply += more
    known = f"{heard} OK".lower()
    if (
        len(reply) > _LONGEST
        or not _POLITE.search(reply)
        or _FOREIGN.search(reply)
        or _SLIP.search(reply)
        or _OFFER.search(reply)
        or _CLAIM.search(said)
        or any(word.lower() not in known for word in _WORD.findall(reply))
        or re.sub(r"\W", "", reply) == re.sub(r"\W", "", heard)
    ):
        log.info("reply of the quick model not used: %r", said)
        return None
    return reply
