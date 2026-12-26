"""The conversation as the user sees it, with scripted models."""

import asyncio
from collections.abc import AsyncGenerator, Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import pytest

from jarvis.core import instant
from jarvis.core.core import Core
from jarvis.core.events import Event, EventBus, JarvisSaid, Problem, Source, State, StateChanged
from jarvis.core.expert import Expert
from jarvis.core.ollama import ModelError, ModelMissing, ModelUnreachable
from jarvis.core.quick import QuickAI

DELIVERED = object()


class Model:
    """Plays its scripts one after another: text, pauses, errors, and events to wait for."""

    name = "scripted"

    def __init__(self) -> None:
        self.scripts: list[list[Any]] = []
        self.asked: list[list[dict[str, str]]] = []

    async def stream(
        self,
        messages: Sequence[dict[str, str]],
        *,
        max_tokens: int,
        stop: Sequence[str] = (),
        on_delivered: Callable[[], None] | None = None,
    ) -> AsyncGenerator[str]:
        self.asked.append(list(messages))
        for step in self.scripts.pop(0):
            if step is DELIVERED:
                assert on_delivered
                on_delivered()
            elif isinstance(step, asyncio.Event):
                await step.wait()
            elif isinstance(step, float):
                await asyncio.sleep(step)
            elif isinstance(step, Exception):
                raise step
            else:
                yield step


class Mouth:
    def __init__(self) -> None:
        self.replies: list[list[str]] = []
        self.speaking = False
        self.held = 0
        self.stopped = 0

    def open(self, *, urgent: bool, on_start: Callable[[], None]) -> "Mouth":
        assert self.held or not urgent or self.replies, "the first reply is worded while nothing else is said"
        self.replies.append([])
        on_start()
        return self

    def feed(self, sentence: str) -> None:
        self.replies[-1].append(sentence)

    def close(self) -> None:
        pass

    def interrupt(self) -> bool:
        speaking, self.speaking = self.speaking, False
        return speaking

    def stop(self) -> None:
        self.stopped += 1

    @contextmanager
    def hold(self) -> Iterator[None]:
        self.held += 1
        yield
        self.held -= 1


class Table:
    """JARVIS and the user in one room."""

    def __init__(self, progress_after: float = 60, timeout: float = 60) -> None:
        self.quick, self.expert, self.mouth = Model(), Model(), Mouth()
        self.events: list[Event] = []
        self.slept = 0
        bus = EventBus()
        bus.subscribe(self.events.append)
        self.core = Core(
            quick=QuickAI(self.quick, 0.2),  # type: ignore[arg-type]
            expert=Expert(self.expert, max_tokens=100, timeout=timeout),  # type: ignore[arg-type]
            mouth=self.mouth,
            bus=bus,
            progress_after=progress_after,
            on_sleep=self._sleep,
        )

    def _sleep(self) -> None:
        self.slept += 1

    async def say(self, text: str) -> None:
        await self.core.handle(text, by_voice=False)

    async def quiet(self) -> None:
        async with asyncio.timeout(2):
            while self.core.tasks.active:
                await asyncio.sleep(0.001)

    @property
    def heard(self) -> list[tuple[Source, str]]:
        """What JARVIS said, since the last look."""
        said = [(e.source, e.text) for e in self.events if isinstance(e, JarvisSaid)]
        self.events[:] = [e for e in self.events if not isinstance(e, JarvisSaid)]
        return said

    @property
    def problems(self) -> list[str]:
        return [e.text for e in self.events if isinstance(e, Problem)]

    @property
    def states(self) -> list[State]:
        return [e.state for e in self.events if isinstance(e, StateChanged)]


@pytest.fixture
def table() -> Table:
    return Table()


async def test_fixed_reply_asks_no_model(table: Table) -> None:
    await table.say("おはよう")
    assert table.heard == [(Source.INSTANT, "おはようございます。")]
    assert table.quick.asked == table.expert.asked == []


async def test_small_talk_is_answered_by_the_quick_model(table: Table) -> None:
    table.quick.scripts = [["寒い", "ですね。", "暖かくしてください。"]]
    await table.say("今日は寒いね")
    assert table.heard == [(Source.QUICK, "寒いですね。暖かくしてください。")]
    assert table.expert.asked == []


@pytest.mark.parametrize(
    ("said", "kept"),
    [
        ("暑いですね。水分をとりましょう。気をつけて。", "暑いですね。水分をとりましょう。"),
        ("暑いですね。何かお手伝いできることがあればお申し付けください。", "暑いですね。"),
        ("暑いですね。夏はまだまだ続きますので、熱中症には十分に気をつけてくださいね。", "暑いですね。"),
        ("暑いですね。どういたしまして。", "暑いですね。"),
        ("おめでとうございます。よくできました。", "おめでとうございます。よくできました。"),
        ("OKです。", "OKです。"),
    ],
)
async def test_quick_replies_are_kept_short(table: Table, said: str, kept: str) -> None:
    table.quick.scripts = [[said]]
    await table.say("今日は暑いね")
    assert table.heard == [(Source.QUICK, kept)]


async def test_a_question_goes_straight_to_the_expert(table: Table) -> None:
    table.expert.scripts = [[DELIVERED, "391です。", "かんたんでしたね。"]]
    await table.say("17かける23は？")
    assert table.heard == [(Source.INSTANT, "計算します。")]
    await table.quiet()
    assert table.heard == [(Source.EXPERT, "391です。"), (Source.EXPERT, "かんたんでしたね。")]
    assert table.quick.asked == []
    assert table.states == [State.THINKING, State.GENERATING, State.IDLE]


async def test_nothing_is_promised_before_the_work_has_begun(table: Table) -> None:
    delivery = asyncio.Event()
    table.expert.scripts = [[delivery, DELIVERED, "はい。"]]
    said = asyncio.create_task(table.say("17かける23は？"))
    await asyncio.sleep(0.02)
    assert table.heard == []
    delivery.set()
    await said
    assert table.heard[0] == (Source.INSTANT, "計算します。")
    await table.quiet()


async def test_nothing_is_promised_when_the_expert_is_not_there(table: Table) -> None:
    table.expert.scripts = [[ModelUnreachable("refused")]]
    await table.say("17かける23は？")
    await table.quiet()
    assert table.heard == [(Source.NOTICE, instant.EXPERT_UNREACHABLE)]
    assert "Ollama" in table.problems[0]


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (ModelMissing("no such model"), instant.EXPERT_MISSING),
        (ModelError("out of memory"), instant.EXPERT_FAILED),
        (ValueError("a mistake in the program"), instant.EXPERT_FAILED),
    ],
)
async def test_failures_are_told_once(table: Table, error: Exception, said: str) -> None:
    table.expert.scripts = [[DELIVERED, 0.02, error]]
    await table.say("17かける23は？")
    await table.quiet()
    assert table.heard == [(Source.INSTANT, "計算します。"), (Source.NOTICE, said)]
    assert len(table.problems) == 1


async def test_a_mistake_in_the_program_is_told_and_passes(table: Table) -> None:
    table.quick.scripts = [[ValueError("not foreseen")], ["お疲れさまです。"]]
    await table.say("今日は寒いね")
    await table.say("疲れたなあ")
    assert table.heard == [(Source.NOTICE, instant.EXPERT_FAILED), (Source.QUICK, "お疲れさまです。")]


async def test_an_expert_that_is_too_slow_is_given_up() -> None:
    table = Table(timeout=0.02)
    table.expert.scripts = [[DELIVERED, 5.0, "はい。"]]
    await table.say("17かける23は？")
    await table.quiet()
    assert table.heard[-1] == (Source.NOTICE, instant.EXPERT_TOO_SLOW)


async def test_the_quick_model_hands_on_what_it_can_not_answer(table: Table) -> None:
    table.quick.scripts = [["@"]]
    table.expert.scripts = [[DELIVERED, "はい。"]]
    await table.say("例の件が終わった")
    await table.quiet()
    # Not 「はい。」: that would be a yes if it was a question.
    assert table.heard == [(Source.INSTANT, "そうですね、少し考えます。"), (Source.EXPERT, "はい。")]


@pytest.mark.parametrize(
    "script",
    [
        [5.0, "遅い。"],
        [ModelUnreachable("refused")],
        ["途中で切れた返事"],
        ["今日は寒いね。"],
        ["안녕하세요."],
        ["Das ist kalt."],
        ["とても" * 20 + "長い返事です。"],
        ["けんかhappened。"],
        ["掃除しましょうか。"],
        ["了解しました。温度を下げますね。"],
        ["消しました。"],
        ["はい。"],
        ["暖かくしましょう。暖房をつけましょう。"],
        ["それは困ったですね。"],
        ["肩COですね。"],
        ["大丈夫？助けるよ。"],
        [""],
    ],
    ids=[
        "slow",
        "gone",
        "unfinished",
        "echo",
        "korean",
        "german",
        "long",
        "mixed",
        "offer",
        "claim",
        "done",
        "yes",
        "device",
        "slip",
        "letters",
        "rude",
        "empty",
    ],
)
async def test_an_unfit_quick_reply_is_not_used(table: Table, script: list[Any]) -> None:
    table.quick.scripts = [script]
    table.expert.scripts = [[DELIVERED, "寒いですね。"]]
    await table.say("今日は寒いね")
    await table.quiet()
    assert [source for source, _ in table.heard] == [Source.INSTANT, Source.EXPERT]


async def test_the_conversation_goes_on_while_the_expert_works(table: Table) -> None:
    thinking = asyncio.Event()
    table.expert.scripts = [[DELIVERED, thinking, "富士山は3776メートルです。"]]
    table.quick.scripts = [["お疲れさまです。"]]
    await table.say("富士山の高さを教えて")
    await table.say("疲れたなあ")
    await table.say("おはよう")
    assert [text for _, text in table.heard][1:] == ["お疲れさまです。", "おはようございます。"]
    thinking.set()
    await table.quiet()
    # By now the user is somewhere else, so the answer says what it is about.
    assert [text for _, text in table.heard] == [
        "「富士山の高さを教えて」の件です。",
        "富士山は3776メートルです。",
    ]


async def test_a_second_question_waits_and_says_so(table: Table) -> None:
    thinking = asyncio.Event()
    table.expert.scripts = [[DELIVERED, thinking, "一つ目の答え。"], [DELIVERED, "二つ目の答え。"]]
    await table.say("17かける23は？")
    await table.say("125足す78は？")
    assert [text for _, text in table.heard] == ["計算します。", instant.QUEUED]
    thinking.set()
    await table.quiet()
    assert [text for _, text in table.heard] == [
        "「17かける23は」の件です。",
        "一つ目の答え。",
        "二つ目の答え。",
    ]


async def test_long_work_is_mentioned_once() -> None:
    table = Table(progress_after=0.02)
    table.expert.scripts = [[DELIVERED, 0.1, "できました。"]]
    await table.say("17かける23は？")
    await table.quiet()
    assert [text for _, text in table.heard] == ["計算します。", instant.STILL_WORKING, "できました。"]


async def test_stop_ends_the_work(table: Table) -> None:
    table.expert.scripts = [[DELIVERED, "始めます。", 5.0, "言わないはず。"]]
    await table.say("17かける23は？")
    await asyncio.sleep(0.01)
    await table.say("ストップ")
    assert not table.core.tasks.active
    assert [text for _, text in table.heard] == ["計算します。", "始めます。", instant.STOPPED]
    assert table.mouth.stopped == 1
    await table.say("ストップ")
    assert [text for _, text in table.heard] == [instant.NOTHING_TO_STOP]
    assert table.core.state is State.IDLE


async def test_stop_while_only_speaking(table: Table) -> None:
    table.mouth.speaking = True
    await table.say("止めて")
    assert [text for _, text in table.heard] == [instant.STOPPED]


async def test_repeat(table: Table) -> None:
    await table.say("もう一度言って")
    assert [text for _, text in table.heard] == [instant.NOTHING_TO_REPEAT]
    table.expert.scripts = [[DELIVERED, "391です。", "以上です。"]]
    await table.say("17かける23は？")
    await table.quiet()
    _ = table.heard
    for _ in range(2):
        await table.say("もう一回")
        assert [text for _, text in table.heard] == ["391です。以上です。"]


async def test_good_night_puts_the_microphone_to_sleep(table: Table) -> None:
    await table.say("おやすみ")
    assert table.slept == 1


async def test_an_answer_to_the_expert_goes_to_the_expert(table: Table) -> None:
    table.expert.scripts = [[DELIVERED, "ご予算はいくらですか？"], [DELIVERED, "では温泉はどうでしょう。"]]
    await table.say("旅行先のおすすめを考えて")
    await table.quiet()
    await table.say("5万円くらい")
    await table.quiet()
    assert table.quick.asked == []
    assert [m["content"] for m in table.expert.asked[1][1:3]] == [
        "旅行先のおすすめを考えて",
        "ご予算はいくらですか？",
    ]


async def test_a_nod_can_be_an_answer(table: Table) -> None:
    table.expert.scripts = [[DELIVERED, "詳しく説明しましょうか？"], [DELIVERED, "では詳しく。"]]
    await table.say("虹の仕組みを教えて")
    await table.quiet()
    await table.say("はい")
    await table.quiet()
    assert [text for _, text in table.heard][-2:] == [instant.NOD, "では詳しく。"]


async def test_a_nod_that_answers_nothing(table: Table) -> None:
    await table.say("なるほどね")
    await table.say("はい")
    assert [text for _, text in table.heard] == [instant.NOD, instant.NOD]
    # A cough is easily taken for this one, so nothing is said to it.
    await table.core.handle("うん", by_voice=True)
    assert table.heard == []


async def test_code_is_shown_but_not_read(table: Table) -> None:
    table.expert.scripts = [[DELIVERED, "こちらです。\n```python\na = 1\nb = 2\n```\nお試しください。"]]
    await table.say("Pythonのコードを書いて")
    await table.quiet()
    assert [text for _, text in table.heard][1:] == ["こちらです。", "a = 1", "b = 2", "お試しください。"]
    assert table.mouth.replies[-1] == ["こちらです。", instant.CODE_ON_SCREEN, "お試しください。"]


async def test_repeating_an_answer_with_code_does_not_read_the_code(table: Table) -> None:
    table.expert.scripts = [[DELIVERED, "こちらです。\n```\na = 1\nb = 2\n```\nお試しください。"]]
    await table.say("Pythonのコードを書いて")
    await table.quiet()
    await table.say("もう一度")
    assert table.mouth.replies[-1] == ["こちらです。", instant.CODE_ON_SCREEN, "お試しください。"]


async def test_the_prompt_of_the_expert_keeps_its_beginning(table: Table) -> None:
    """Only then can Ollama take it from its cache. The clock changes, so it has to be at the end."""
    table.expert.scripts = [[DELIVERED, "一。"], [DELIVERED, "二。"]]
    for question in ("17かける23は？", "125足す78は？"):
        await table.say(question)
        await table.quiet()
    first, second = table.expert.asked
    assert second[0] == first[0]
    assert "（現在の日時: " in second[-1]["content"]
    assert not any("（現在の日時: " in m["content"] for m in second[:-1])


async def test_one_utterance_at_a_time(table: Table) -> None:
    """Typed and spoken input can come at the same moment; the replies keep the order."""
    table.quick.scripts = [[0.05, "寒いですね。"]]
    await asyncio.gather(table.say("今日は寒いね"), table.say("おはよう"))
    assert [text for _, text in table.heard] == ["寒いですね。", "おはようございます。"]


async def test_listening_state(table: Table) -> None:
    table.core.listening = True
    table.expert.scripts = [[DELIVERED, "はい。"]]
    await table.say("17かける23は？")
    await table.quiet()
    table.core.listening = False
    assert table.states == [
        State.LISTENING,
        State.THINKING,
        State.GENERATING,
        State.LISTENING,
        State.IDLE,
    ]
