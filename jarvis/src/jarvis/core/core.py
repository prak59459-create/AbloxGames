"""JARVIS CORE: takes what the user says and decides who answers.

Fixed replies come first, then the quick model for small talk, and
everything else goes to the expert as a background task, so the conversation
can go on meanwhile.
"""

import asyncio
import logging
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, aclosing
from typing import Protocol

from . import instant
from .conversation import Conversation, Turn
from .events import EventBus, JarvisSaid, Problem, Source, State, StateChanged, UserSaid
from .expert import Expert, ExpertTooSlow
from .instant import Action, Instant, Work
from .ollama import ModelError, ModelMissing, ModelUnreachable
from .quick import QuickAI
from .tasks import Task, TaskManager, TaskStatus, WorkFailed
from .text import Segment, SentenceSplitter, cut, speakable

log = logging.getLogger(__name__)

# How long the first reply may wait for the news that the work has begun.
_START_LIMIT = 3.0


class Speech(Protocol):
    """One reply being read aloud; more sentences can follow until it is closed."""

    def feed(self, sentence: str) -> None: ...

    def close(self) -> None: ...


class Mouth(Protocol):
    """Reads replies aloud."""

    def open(self, *, urgent: bool, on_start: Callable[[], None]) -> Speech:
        """Starts a reply. An urgent one goes ahead of those that are still waiting."""

    def interrupt(self) -> bool:
        """Ends the reply that is being read; False if there was none."""

    def stop(self) -> None:
        """Ends that reply and all that are waiting."""

    def hold(self) -> AbstractContextManager[None]:
        """No new reply begins while this is held."""


class Core:
    def __init__(
        self,
        *,
        quick: QuickAI,
        expert: Expert,
        mouth: Mouth,
        bus: EventBus,
        progress_after: float,
        on_sleep: Callable[[], None] = lambda: None,
    ) -> None:
        self.state = State.IDLE
        self.conversation = Conversation()
        self.tasks = TaskManager(on_change=self._refresh_state)
        self._quick = quick
        self._expert = expert
        self._mouth = mouth
        self._bus = bus
        self._progress_after = progress_after
        self._on_sleep = on_sleep
        self._listening = False
        self._one_at_a_time = asyncio.Lock()

    @property
    def listening(self) -> bool:
        return self._listening

    @listening.setter
    def listening(self, now: bool) -> None:
        self._listening = now
        self._refresh_state()

    async def handle(self, text: str, *, by_voice: bool, heard: float | None = None) -> None:
        """Answers one utterance, or gets the answer under way. `heard` is when the user stopped talking."""
        text = text.strip()
        if not text:
            return
        heard = heard or time.perf_counter()
        async with self._one_at_a_time:
            turn = self.conversation.add(text, by_voice=by_voice, heard=heard)
            self._bus.publish(UserSaid(turn.id, text, by_voice))
            with self._mouth.hold():
                try:
                    await self._answer(turn)
                except Exception as error:
                    self._tell_failure(turn, error)

    async def _answer(self, turn: Turn) -> None:
        text = turn.user
        interrupted = self._mouth.interrupt()
        asked = self.conversation.answers_a_question(turn)
        fixed = instant.match(text)
        nods = fixed is not None and fixed.action is Action.NOD
        if fixed and not (nods and asked):
            await self._reply_instantly(turn, fixed, interrupted)
            return
        work = Work.NOD if nods else instant.work_for(text)
        if work is None and not asked and (reply := await self._quick.reply(instant.tidy(text))):
            self._say(turn, reply, Source.QUICK)
            turn.finish(reply, Source.QUICK)
            return
        await self._delegate(turn, work or Work.CHAT)

    def announce(self, text: str) -> None:
        """Says something that is not a reply."""
        self._bus.publish(JarvisSaid(0, text, Source.NOTICE))
        _read(self._mouth.open(urgent=False, on_start=lambda: None), text)

    async def stop(self) -> bool:
        """Falls silent and drops all work; False if there was nothing to stop."""
        speaking = self._mouth.interrupt()
        self._mouth.stop()
        return await self.tasks.cancel_all() > 0 or speaking

    async def _reply_instantly(self, turn: Turn, fixed: Instant, interrupted: bool) -> None:
        text = fixed.text
        if fixed.action is Action.NOD and not text:
            if turn.by_voice:
                return
            text = instant.NOD
        if fixed.action is Action.STOP:
            stopped = await self.stop()
            text = instant.STOPPED if stopped or interrupted else instant.NOTHING_TO_STOP
        elif fixed.action is Action.REPEAT:
            text = self.conversation.last_reply() or instant.NOTHING_TO_REPEAT
        self._say(turn, text, Source.INSTANT)
        if fixed.action is not Action.REPEAT:
            turn.finish(text, Source.INSTANT)
        if fixed.action is Action.SLEEP:
            self._on_sleep()

    async def _delegate(self, turn: Turn, work: Work) -> None:
        """Hands the turn to the expert, and says so once that is true."""
        acknowledged = asyncio.Event()
        task = self.tasks.submit(turn.user, lambda task: self._think(task, turn, acknowledged))
        status = await task.outcome_of_start(_START_LIMIT)
        if status is TaskStatus.QUEUED:
            self._say(turn, instant.QUEUED, Source.INSTANT)
        elif status is TaskStatus.RUNNING:
            self._say(turn, instant.starting(work), Source.INSTANT)
        acknowledged.set()

    async def _think(self, task: Task, turn: Turn, acknowledged: asyncio.Event) -> None:
        answer = _Answer(self, turn)
        notice = asyncio.create_task(self._say_still_working(task, turn))
        try:
            pieces = self._expert.answer(self.conversation, turn, task.began)
            async with aclosing(pieces):
                async for piece in pieces:
                    await acknowledged.wait()
                    task.produces()
                    answer.add(piece)
            answer.complete()
            if not answer.told:
                raise ModelError("the answer was empty")
        except Exception as error:
            self._tell_failure(turn, error)
            raise WorkFailed from error
        finally:
            notice.cancel()
            answer.close()

    async def _say_still_working(self, task: Task, turn: Turn) -> None:
        await asyncio.sleep(self._progress_after)
        if not task.producing and not task.over:
            self._say(turn, instant.STILL_WORKING, Source.INSTANT)

    def _tell_failure(self, turn: Turn, error: Exception) -> None:
        expected = isinstance(error, ModelError)
        log.warning("turn %d: %s: %s", turn.id, type(error).__name__, error, exc_info=not expected)
        match error:
            case ModelMissing():
                said = instant.EXPERT_MISSING
                model = self._expert.model.name
                self._bus.publish(Problem(f"モデル {model} がありません。setup.bat を実行してください。"))
            case ModelUnreachable():
                said = instant.EXPERT_UNREACHABLE
                self._bus.publish(
                    Problem("Ollama につながりません。Ollama が起動しているか確認してください。")
                )
            case ExpertTooSlow():
                said = instant.EXPERT_TOO_SLOW
            case _:
                said = instant.EXPERT_FAILED
                self._bus.publish(
                    Problem(f"答えを作れませんでした: {error}（詳しくは data/logs/jarvis.log）")
                )
        self._say(turn, said, Source.NOTICE)

    def _say(self, turn: Turn, text: str, source: Source) -> None:
        self._bus.publish(JarvisSaid(turn.id, text, source))
        _read(self._mouth.open(urgent=True, on_start=lambda: _note(turn, "first reply")), text)

    def _refresh_state(self) -> None:
        busy = [t for t in self.tasks.active if t.status in (TaskStatus.STARTING, TaskStatus.RUNNING)]
        if any(t.producing for t in busy):
            state = State.GENERATING
        elif busy:
            state = State.THINKING
        else:
            state = State.LISTENING if self._listening else State.IDLE
        if state is not self.state:
            self.state = state
            self._bus.publish(StateChanged(state))


class _Answer:
    """The expert's answer on its way to the user, sentence by sentence."""

    def __init__(self, core: Core, turn: Turn) -> None:
        self.told = False
        self._core = core
        self._turn = turn
        self._splitter = SentenceSplitter()
        self._speech: Speech | None = None
        self._whole = ""
        self._code_mentioned = False

    def add(self, piece: str) -> None:
        self._whole += piece
        for segment in self._splitter.feed(piece):
            self._tell(segment)

    def complete(self) -> None:
        for segment in self._splitter.flush():
            self._tell(segment)

    def close(self) -> None:
        """Ends the reply, finished or not. What was said stays in the conversation."""
        if self._speech:
            self._speech.close()
        if self.told:
            self._turn.finish(self._whole.strip(), Source.EXPERT)

    def _tell(self, segment: Segment) -> None:
        core, turn = self._core, self._turn
        if self._speech is None:
            self._speech = core._mouth.open(urgent=False, on_start=lambda: _note(turn, "answer"))
            if core.conversation.latest is not turn:
                self._tell_which()
        core._bus.publish(JarvisSaid(turn.id, segment.text, Source.EXPERT, first=not self.told))
        self.told = True
        if not segment.code:
            self._speech.feed(speakable(segment.text))
        elif not self._code_mentioned:
            self._code_mentioned = True
            self._speech.feed(instant.CODE_ON_SCREEN)

    def _tell_which(self) -> None:
        """The conversation has moved on, so say what this is the answer to."""
        asked = instant.tidy(self._turn.user).rstrip("。、.,?？!！")
        which = f"「{asked}」の件です。" if len(asked) <= 20 else "先ほどのご質問の件です。"
        self._core._bus.publish(JarvisSaid(self._turn.id, which, Source.EXPERT))
        self.told = True
        assert self._speech
        self._speech.feed(which)


def _read(speech: Speech, text: str) -> None:
    """Reads a whole reply aloud, one sentence at a time: the first is made sooner than all of it."""
    code_mentioned = False
    for segment in cut(text):
        if not segment.code:
            speech.feed(speakable(segment.text))
        elif not code_mentioned:
            code_mentioned = True
            speech.feed(instant.CODE_ON_SCREEN)
    speech.close()


def _note(turn: Turn, what: str) -> None:
    """Logs how long the user waited for the first sound of a reply."""
    if what not in turn.waited:
        turn.waited[what] = time.perf_counter() - turn.heard
        log.info("turn %d: %s after %.0f ms", turn.id, what, turn.waited[what] * 1000)
