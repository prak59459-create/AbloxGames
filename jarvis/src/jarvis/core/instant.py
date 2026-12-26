"""Fixed replies: everything that can be decided and said without asking a model.

Every phrase here is known before it is needed, so the voice for it is made
once and then played with no wait (see fixed_phrases).
"""

import random
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from .text import cut


class Action(StrEnum):
    REPLY = "reply"
    STOP = "stop"
    REPEAT = "repeat"
    SLEEP = "sleep"
    NOD = "nod"


@dataclass(frozen=True)
class Instant:
    action: Action
    text: str = ""


READY = "起動しました。ご用件をどうぞ。"
NOD = "はい。"
STOPPED = "止めました。"
NOTHING_TO_STOP = "はい、待機しています。"
NOTHING_TO_REPEAT = "まだ何もお話ししていません。"
QUEUED = "今の作業が終わりしだい、取りかかります。"
STILL_WORKING = "もう少しかかります。"
CODE_ON_SCREEN = "コードは画面に表示しました。"
EXPERT_UNREACHABLE = "すみません。考えるためのモデルにつながりませんでした。"
EXPERT_MISSING = "すみません。考えるためのモデルが、まだ入っていません。"
EXPERT_TOO_SLOW = "すみません。時間がかかりすぎたので、中止しました。"
EXPERT_FAILED = "すみません。うまく答えを作れませんでした。"

# Whole utterances only: 「止めて」 stops JARVIS, 「音楽を止めて」 is a request.
_COMMANDS: list[tuple[Action, str, str]] = [
    (
        Action.STOP,
        r"(ストップ|止めて|とめて|止まって|やめて|中止|中断|キャンセル)(して|ください|下さい|お願い|お願いします)*"
        r"|やっぱり?(いい|やめ)(や|よ|です|ます|る)?|もういい(や|よ|です)?|静かに(して)?(ください)?|黙って",
        "",
    ),
    (
        Action.REPEAT,
        r"もう(一度|いちど|一回|いっかい|1度|1回)(言って|いって|お願い|お願いします|教えて|ください|くれる)*"
        r"|(今|いま)?(なんて|何て)(言った|いった|言いました)?(の|か)?|聞こえな(い|かった)(です)?|聞き取れなかった",
        "",
    ),
    (Action.SLEEP, r"おやすみ(なさい)?", "おやすみなさい。"),
    (
        Action.SLEEP,
        r"待機(して)?(ください|いて)?|(以上|いじょう)(です)?|またね|じゃあね|バイバイ|さようなら",
        "はい、待機します。",
    ),
]

# Said in passing. 「はい」 may also be the answer to a question that the expert has asked, and a cough
# is easily heard as 「うん」, so what to make of these depends on the conversation.
_BARE_NOD = r"(うん)+|ええ|はい|ああ|おお|へえ|へー|ほう|ふーん|ふうん"
_NOD = (
    rf"({_BARE_NOD})?[、,\s]*(わかった|分かった|了解|りょうかい|オーケー|オッケー|ok|わかりました|分かりました)(よ|です)?"
    rf"|({_BARE_NOD})?[、,\s]*(そうなんだ|そうなの|そっか|そうか|そうだね|そうですね|なるほど)(ね|な|です|ですね)?"
)

_REPLIES: list[tuple[str, str]] = [
    (r"おはよう(ございます)?", "おはようございます。"),
    (r"こんにちは|こんにちわ", "こんにちは。"),
    (r"こんばんは|こんばんわ", "こんばんは。"),
    (r"はじめまして|初めまして", "はじめまして。ジャービスです。"),
    (r"ただいま", "お帰りなさい。"),
    (r"(行|い)ってきます", "いってらっしゃい。"),
    (
        r"(どうも)?ありがと(う)?(ございます|ございました|ね)?|サンキュー|助かった(よ)?|助かりました",
        "どういたしまして。",
    ),
    (r"(お疲れ|おつかれ)(さま|様)?(です|でした)?", "お疲れさまです。"),
    (r"(ごめん|ごめんね|ごめんなさい|すみません|すまない)", "お気になさらず。"),
    (r"よろしく(ね|お願い|お願いします)?", "こちらこそ、よろしくお願いします。"),
    (
        r"(すごい|さすが|えらい|偉い|賢い|かしこい|天才|完璧)(ね|な|だね|だな|です|ですね|じゃん)?",
        "恐れ入ります。",
    ),
    (
        r"(聞こえ|きこえ)(る|てる|ている|ますか|てますか|ていますか)|マイクテスト|テスト",
        "はい、聞こえています。",
    ),
    (r"(いる|います|居る|起きてる|起きてますか|いますか)", "はい、おります。"),
    (r"元気(ですか)?|調子は?(どう|いかが)?(ですか)?", "はい、いつでもお手伝いできます。"),
    (
        r"(あなた|君|きみ)(は|って)?(誰|だれ|何者)(ですか|なの)?|名前(は|を教えて)?(何|なに)?(ですか)?",
        "ジャービスです。",
    ),
]

_CALLED = "はい、何でしょうか。"

# 「ジャービス、今何時」 and 「ジャービス今何時」 address JARVIS; 「ジャービスの声」 is about it.
_NAME = re.compile(
    r"^(ねえ|ねぇ|おい|ヘイ|へい|hey|ok)?[、,\s]*(ジャー?[ビヴ]ィ?ス|ジャーヴィス|jarvis)(さん)?"
    r"([、,。!?！？\s]+|(?![のはがをにと]|も(?!う)|って))",
    re.I,
)
_FILLER = re.compile(
    r"^((えーっと|えーと|えっと|ええと|えー|あのー|あのさ|あの|うーんと|うーん|んーと|んー)[、,\s]*)+"
)
_EDGE = re.compile(r"^[\s、。,.!?！？…・~〜ー]+|[\s、。,.!?！？…・~〜ー]+$")

_TIME = re.compile(
    r"(今|いま|現在)?の?(時間|時刻)?(は|って)?(何時|なんじ)(ですか|だっけ|かな|か|なの|ごろ)?"
    r"|(今|いま|現在)?の?(時間|時刻)(は|って)?(を?教えて(ください)?|わかる|分かる)?"
)
_DATE = re.compile(
    r"(今日|きょう)(は|って)?(何日|何月何日|何曜日?|なんにち|なんようび?)(ですか|だっけ|かな|か|なの)?"
    r"|(今日|きょう)の?(日付|日にち|曜日)(は|って)?(を?教えて(ください)?)?"
)
_WEEKDAYS = "月火水木金土日"


def tidy(text: str) -> str:
    """The utterance without the name it was addressed to, hesitations and stray punctuation."""
    text = unicodedata.normalize("NFKC", text).strip()
    text = _FILLER.sub("", text)
    text = _NAME.sub("", text)
    text = _FILLER.sub("", text)
    return text.strip()


def match(heard: str, now: datetime | None = None) -> Instant | None:
    """The fixed reply to an utterance, or None when it takes a model."""
    text = _EDGE.sub("", tidy(heard)).lower()
    if not text:
        named = _NAME.match(_FILLER.sub("", unicodedata.normalize("NFKC", heard).strip()))
        return Instant(Action.REPLY, _CALLED) if named else None
    for action, pattern, reply in _COMMANDS:
        if re.fullmatch(pattern, text):
            return Instant(action, reply)
    for pattern, reply in _REPLIES:
        if re.fullmatch(pattern, text):
            return Instant(Action.REPLY, reply)
    if re.fullmatch(_BARE_NOD, text):
        return Instant(Action.NOD)
    if re.fullmatch(_NOD, text):
        return Instant(Action.NOD, NOD)
    now = now or datetime.now()
    if _TIME.fullmatch(text):
        return Instant(
            Action.REPLY, f"{now.hour}時{now.minute}分です。" if now.minute else f"ちょうど{now.hour}時です。"
        )
    if _DATE.fullmatch(text):
        return Instant(Action.REPLY, f"今日は{now.month}月{now.day}日、{_WEEKDAYS[now.weekday()]}曜日です。")
    return None


class Work(StrEnum):
    """What kind of thinking a request takes; it only picks the wording of the first answer."""

    CHAT = "chat"
    CALCULATE = "calculate"
    WRITE = "write"
    SORT_OUT = "sort_out"
    ADVISE = "advise"
    EXPLAIN = "explain"
    OTHER = "other"


# Searching, calendars and devices come in later phases. Until then nothing here may claim to look
# something up or switch something on, so such requests get the neutral wording.
_NOT_YET = re.compile(
    r"予定|スケジュール|天気|気温|ニュース|検索|調べ|電気|照明|ライト|エアコン|暖房|冷房|カーテン|テレビ|音楽|動画"
    r"|アプリ|ファイル|フォルダ|ブラウザ|パソコン|部屋の|玄関|(つけ|付け|消し|開い|閉め|起動し|再生し|送っ)て"
)

_WORK: list[tuple[Work, re.Pattern[str]]] = [
    (
        Work.CALCULATE,
        re.compile(
            r"計算|足す|たす|引く|掛ける|かける\d|\d.*かける|割る|何倍|何パーセント|合計|平均|\d\s*[-+*/×÷]\s*\d"
        ),
    ),
    (
        Work.SORT_OUT,
        re.compile(r"要約|まとめて|整理して|比較|比べ|違い|(高さ|長さ|大きさ|値段|時間|距離)の?差"),
    ),
    (
        Work.WRITE,
        re.compile(
            r"(書い|作っ|つくっ|作成し|訳し|翻訳し|直し|添削し)て|(文章|文面|メール|作文|コード|関数|プログラム).*(考え|書|作)"
        ),
    ),
    (
        Work.ADVISE,
        re.compile(
            r"おすすめ|オススメ|お勧め|どう思|どうしよう|どうすれば|どうしたら|いいかな|いいと思う|迷って|相談|アイデア|アイディア"
        ),
    ),
    (
        Work.EXPLAIN,
        re.compile(
            r"教えて|説明|とは$|って(何|なに|なん|どう|どんな)|仕組み|しくみ|意味|理由|なぜ|どうして|いつから"
            # Not 「旅行なんで」, where it gives a reason.
            r"|(?<![一-龯ァ-ヶー])なんで"
            r"|(何|なに|誰|だれ|どこ|いつ|いくつ|いくら|どれくらい|どのくらい)(です|でしょう|だ|な|に|が|の|まで|$)"
        ),
    ),
]

_ASKS = re.compile(
    r"何(?!か|も|でもな|となく)|なに(?!か|も)|(?<![一-龯ァ-ヶー])なん(で|の|に|て|時|日|人|個)|誰|だれ|どこ|いつ(?!も|か|の間)"
    r"|どう(?!も|ぞ|いたし|せ)|どの|どれ|どっち|どちら|どんな|いくつ|いくら|なぜ"
    r"|[?？]$|(です|ます|ました|でした|でしょう|ません)か$|(かな|かい|だっけ|っけ|かしら)$|って$"
    r"|(て|で)(ください|下さい|くれ|くれる|くれない|ほしい|欲しい|もらえる|もらえない|みて|おいて)|お願い|頼む|頼みたい"
    r"|(調べ|確認し|探し|見せ|出し|開い|閉め|つけ|付け|消し|起動し|再生し|読ん|送っ|手伝っ|覚え|設定し|予約し|続け|考え)て$"
    # 「東京から大阪までの距離」 asks without a question word.
    r"|(距離|高さ|長さ|大きさ|重さ|深さ|広さ|速さ|面積|人口|首都|値段|料金|確率|順位|意味|由来|語源|歴史|違い|方法|場所|名所|例文|レシピ|[きしちびみりいえけせてねべめれ]方)$"
)
_LONG = 30


def work_for(text: str) -> Work | None:
    """What kind of work a request is, or None when it sounds like small talk."""
    text = tidy(text)
    work = next((work for work, pattern in _WORK if pattern.search(text)), None)
    if work is None and not _ASKS.search(text) and len(text) <= _LONG:
        return None
    return Work.OTHER if work is None or _NOT_YET.search(text) else work


_STARTING: dict[Work, tuple[str, ...]] = {
    Work.CHAT: (NOD,),
    Work.CALCULATE: ("計算します。",),
    Work.WRITE: ("はい、作成します。", "承知しました。書いてみます。"),
    Work.SORT_OUT: ("はい、整理します。",),
    Work.ADVISE: ("そうですね、考えてみます。", "はい、考えてみます。"),
    Work.EXPLAIN: ("はい、お答えします。", "はい、ご説明します。"),
    Work.OTHER: ("少々お待ちください。", "はい、少しお待ちください。"),
}


def starting(work: Work) -> str:
    """What to say once the work has really begun."""
    return random.choice(_STARTING[work])


def fixed_phrases() -> list[str]:
    """The sentences above that can be said word for word, the most urgent first."""
    phrases = [READY, *(p for group in _STARTING.values() for p in group), _CALLED]
    phrases += [reply for _, _, reply in _COMMANDS if reply] + [reply for _, reply in _REPLIES]
    phrases += [STOPPED, NOTHING_TO_STOP, NOTHING_TO_REPEAT, QUEUED, STILL_WORKING, CODE_ON_SCREEN]
    phrases += [EXPERT_UNREACHABLE, EXPERT_MISSING, EXPERT_TOO_SLOW, EXPERT_FAILED]
    return list(dict.fromkeys(segment.text for phrase in phrases for segment in cut(phrase)))
