from datetime import datetime

import pytest

from jarvis.core.instant import Action, Work, fixed_phrases, match, starting, tidy, work_for
from jarvis.core.text import cut

NOW = datetime(2026, 12, 26, 14, 5)


@pytest.mark.parametrize(
    ("heard", "said"),
    [
        ("おはよう", "おはようございます。"),
        ("おはようございます。", "おはようございます。"),
        ("ジャービス、おはよう", "おはようございます。"),
        ("ありがとう！", "どういたしまして。"),
        ("えーっと、ありがとうございました", "どういたしまして。"),
        ("お疲れ様です", "お疲れさまです。"),
        ("聞こえますか？", "はい、聞こえています。"),
        ("ジャービス", "はい、何でしょうか。"),
        ("ねえ、ジャービス。", "はい、何でしょうか。"),
        ("Hey Jarvis", "はい、何でしょうか。"),
        ("今何時？", "14時5分です。"),
        ("今の時刻を教えて", "14時5分です。"),
        ("今日は何曜日ですか", "今日は12月26日、土曜日です。"),
        ("今日の日付は？", "今日は12月26日、土曜日です。"),
    ],
)
def test_fixed_reply(heard: str, said: str) -> None:
    found = match(heard, NOW)
    assert found
    assert (found.action, found.text) == (Action.REPLY, said)


@pytest.mark.parametrize(
    ("heard", "action"),
    [
        ("ストップ", Action.STOP),
        ("止めてください", Action.STOP),
        ("やっぱりいいや", Action.STOP),
        ("静かにして", Action.STOP),
        ("もう一度言って", Action.REPEAT),
        ("なんて言ったの？", Action.REPEAT),
        ("おやすみ", Action.SLEEP),
        ("以上です", Action.SLEEP),
        ("うん", Action.NOD),
        ("へえ、そうなんだ", Action.NOD),
        ("うん、わかった", Action.NOD),
        ("なるほどね", Action.NOD),
    ],
)
def test_command(heard: str, action: Action) -> None:
    found = match(heard, NOW)
    assert found
    assert found.action is action


@pytest.mark.parametrize(
    "heard",
    [
        "",
        "、。",
        "えーっと",
        # These begin or end like a fixed utterance but say something else.
        "音楽を止めて",
        "ありがとうって英語で何て言うの",
        "おはようのスタンプを作って",
        "今何時まで開いてるお店ある？",
        "今日は何の日",
        "ロンドンは今何時",
        "もう一度計算して",
        "明日の予定を調べて",
        "テストが難しかった",
        "わかったことを教えて",
        "はいてる靴がきつい",
    ],
)
def test_no_fixed_reply(heard: str) -> None:
    assert match(heard, NOW) is None


def test_full_hour() -> None:
    found = match("いま何時", datetime(2026, 1, 1, 9, 0))
    assert found
    assert found.text == "ちょうど9時です。"


@pytest.mark.parametrize(
    ("heard", "left"),
    [
        ("えっと、ジャービス、あのー、１７かける２３は？", "17かける23は?"),
        ("ジャービス今日は暑いね", "今日は暑いね"),
        ("ジャービスもう寝るね", "もう寝るね"),
        ("ジャービスの声が好き", "ジャービスの声が好き"),
        ("ジャービスは賢いね", "ジャービスは賢いね"),
    ],
)
def test_tidy(heard: str, left: str) -> None:
    assert tidy(heard) == left


@pytest.mark.parametrize(
    ("text", "work"),
    [
        ("17かける23は", Work.CALCULATE),
        ("125足す78は？", Work.CALCULATE),
        ("英語で自己紹介文を書いて", Work.WRITE),
        ("Pythonで素数を判定する関数を書いて", Work.WRITE),
        ("会議の案内メールの文面を考えてほしい", Work.WRITE),
        ("この文章を要約して", Work.SORT_OUT),
        ("会議の内容をまとめて", Work.SORT_OUT),
        ("三択クイズを作って", Work.WRITE),
        ("富士山とエベレストの高さの差", Work.SORT_OUT),
        ("おすすめの映画ある？", Work.ADVISE),
        ("量子コンピュータってどういう仕組み", Work.EXPLAIN),
        ("空はなんで青いの", Work.EXPLAIN),
        ("日本の人口は？", Work.OTHER),
        ("宿題を手伝って", Work.OTHER),
        ("東京から大阪までの距離", Work.OTHER),
        ("ネクタイの結び方", Work.OTHER),
        ("世界で二番目に高い山", Work.OTHER),
        ("ことわざを一つ", Work.OTHER),
        ("もっと詳しく", Work.OTHER),
        ("しりとりしよう", Work.OTHER),
        ("七時に起こしてね", Work.CHAT),
        ("宿題がわからない", Work.CHAT),
        ("それは違うよ", Work.CHAT),
        ("駅は近い？", Work.CHAT),
        # A nod is enough for what has no end yet.
        ("今日テストだったんだけど", Work.NOD),
        # Nothing may be promised about what JARVIS can't do yet.
        ("明日の予定を調べて", Work.OTHER),
        ("今日の天気を教えて", Work.OTHER),
        ("リビングの電気をつけて", Work.OTHER),
        ("部屋の温度を下げて", Work.OTHER),
        ("音楽をかけて", Work.OTHER),
        ("夕飯を作って", Work.OTHER),
        ("時計を直して", Work.OTHER),
        ("荷物をまとめて", Work.OTHER),
        ("机の上を整理して", Work.OTHER),
    ],
)
def test_requests(text: str, work: Work) -> None:
    assert work_for(text) is work


@pytest.mark.parametrize(
    "text",
    [
        "今日は寒いね",
        "お腹すいたな",
        "なんか暇だなあ",
        "いい天気だね",
        "ちょっと頭が痛い",
        "明日から旅行なんだ",
        "やっと仕事が終わったよ",
        "雨が降ってきた",
        "新しい靴を買ったんだ",
        "旅行なんて久しぶりだな",
    ],
)
def test_small_talk(text: str) -> None:
    assert work_for(text) is None


def test_every_starting_phrase_is_made_beforehand() -> None:
    phrases = fixed_phrases()
    assert len(phrases) == len(set(phrases))
    assert all(phrase.endswith("。") for phrase in phrases)
    for work in Work:
        for _ in range(10):
            assert {segment.text for segment in cut(starting(work))} <= set(phrases)
