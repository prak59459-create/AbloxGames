"""The expert: the big model on the GPU that does the real thinking."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing

from .conversation import Conversation, Turn
from .ollama import Message, ModelError, OllamaModel

_SYSTEM = """あなたは「JARVIS（ジャービス）」という名前の、持ち主を支える音声アシスタントです。返答は音声で読み上げられます。

話し方:
- 落ち着いた丁寧な日本語の話し言葉で答えます。
- 結論を最初に言い、ふつうは3文以内にまとめます。
- 見出し、箇条書き、記号の飾り、絵文字、URLは使いません。
- コードや文章の作成を頼まれたときは、必要な長さで書きます。コードは ``` で囲みます。

できること:
- 質問への回答、説明、相談、アイデア出し、計算、文章やコードの作成。
- 日付と時刻の質問への回答。正しい現在の日時が、発言の後ろの（）の中に毎回付いています。

まだできないこと:
- 予定の確認、Web検索、天気やニュースなど最新の情報の取得、家電の操作、パソコンの操作。
- 頼まれたら、まだできないことを一文で正直に伝えます。実行していないことを、実行したように言いません。

守ること:
- 知らないことや確かでないことは、そう伝えます。
- 相手の発言は音声認識の結果なので、聞き間違いがあれば文脈から正しく読み取ります。"""

_WEEKDAYS = "月火水木金土日"


class ExpertTooSlow(ModelError):
    """Nothing came for longer than the limit."""


class Expert:
    def __init__(self, model: OllamaModel, *, max_tokens: int, timeout: float) -> None:
        self.model = model
        self._max_tokens = max_tokens
        self._timeout = timeout

    async def answer(
        self, conversation: Conversation, turn: Turn, on_delivered: Callable[[], None]
    ) -> AsyncGenerator[str]:
        """The answer to a turn, piece by piece."""
        pieces = self.model.stream(
            _prompt(conversation, turn), max_tokens=self._max_tokens, on_delivered=on_delivered
        )
        async with aclosing(pieces):
            while True:
                try:
                    async with asyncio.timeout(self._timeout):
                        piece = await anext(pieces, None)
                except TimeoutError as error:
                    raise ExpertTooSlow(f"no answer for {self._timeout:.0f} s") from error
                if piece is None:
                    return
                yield piece


def _prompt(conversation: Conversation, turn: Turn) -> list[Message]:
    messages = conversation.messages(turn)
    at = turn.at
    # The clock goes last, so that everything before it stays the same from turn to turn and is read
    # from the model's cache.
    clock = f"{at.year}年{at.month}月{at.day}日 {_WEEKDAYS[at.weekday()]}曜日 {at.hour}時{at.minute}分"
    asked = messages[-1]["content"]
    messages[-1] = {"role": "user", "content": f"{asked}\n\n（現在の日時: {clock}）"}
    return [{"role": "system", "content": _SYSTEM}, *messages]
