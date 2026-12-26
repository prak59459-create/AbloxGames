from jarvis.core.conversation import Conversation
from jarvis.core.events import Source


def test_messages_leave_out_what_has_no_reply_yet() -> None:
    talk = Conversation()
    talk.add("一つ目").finish("答え一", Source.EXPERT)
    talk.add("まだ考え中")
    now = talk.add("三つ目")
    assert talk.messages(now) == [
        {"role": "user", "content": "一つ目"},
        {"role": "assistant", "content": "答え一"},
        {"role": "user", "content": "三つ目"},
    ]


def test_what_came_later_is_not_shown_to_an_earlier_turn() -> None:
    talk = Conversation()
    first = talk.add("一つ目")
    talk.add("二つ目").finish("答え二", Source.QUICK)
    assert talk.messages(first) == [{"role": "user", "content": "一つ目"}]


def test_the_window_moves_in_steps() -> None:
    talk = Conversation(least=2, most=4)
    begins = []
    for number in range(1, 9):
        turn = talk.add(f"発言{number}")
        begins.append(talk.messages(turn)[0]["content"])
        turn.finish("はい", Source.QUICK)
    assert begins == ["発言1"] * 4 + ["発言3"] * 2 + ["発言5"] * 2


def test_last_reply_is_the_one_that_was_given_last() -> None:
    talk = Conversation()
    slow, fast = talk.add("難しい質問"), talk.add("あいさつ")
    assert talk.last_reply() == ""
    fast.finish("こんにちは。", Source.INSTANT)
    slow.finish("長い答え。", Source.EXPERT)
    assert talk.last_reply() == "長い答え。"


def test_an_answer_to_the_question_of_the_expert_is_recognised() -> None:
    talk = Conversation()
    talk.add("旅行の相談").finish("ご予算はどのくらいですか？", Source.EXPERT)
    assert talk.answers_a_question(talk.add("5万円くらい"))

    talk.add("こんにちは").finish("何かご用ですか。", Source.INSTANT)
    assert not talk.answers_a_question(talk.add("特にない"))

    talk.add("富士山").finish("3776メートルです。", Source.EXPERT)
    assert not talk.answers_a_question(talk.add("へえ"))
