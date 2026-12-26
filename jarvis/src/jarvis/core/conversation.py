"""The conversation so far: short-term memory, gone when JARVIS is closed."""

import time
from dataclasses import dataclass, field
from datetime import datetime

from .events import Source

# A question asked longer ago than this is no longer waiting for an answer.
_STILL_WAITING = 180.0


@dataclass
class Turn:
    """One thing the user said, and the reply once there is one."""

    id: int
    user: str
    by_voice: bool
    heard: float
    at: datetime = field(default_factory=datetime.now)
    reply: str = ""
    source: Source | None = None
    replied: float = 0.0
    # Seconds from the end of the utterance to the first sound of each kind of reply.
    waited: dict[str, float] = field(default_factory=dict)

    def finish(self, reply: str, source: Source) -> None:
        self.reply, self.source, self.replied = reply, source, time.monotonic()


class Conversation:
    """Remembers the last turns for the models.

    The window moves in steps, from `most` turns back to `least`: a prompt that
    begins like the one before is read from the model's cache, and one that
    drops its oldest turn every time never is.
    """

    def __init__(self, least: int = 6, most: int = 12) -> None:
        self._least, self._most = least, most
        self._turns: list[Turn] = []
        self._count = 0

    def add(self, user: str, *, by_voice: bool = False, heard: float = 0.0) -> Turn:
        self._count += 1
        turn = Turn(self._count, user, by_voice, heard)
        if len(self._turns) >= self._most:
            self._turns = self._turns[-self._least :]
        self._turns.append(turn)
        return turn

    @property
    def latest(self) -> Turn | None:
        return self._turns[-1] if self._turns else None

    def last_reply(self) -> str:
        """The latest reply worth repeating."""
        done = [t for t in self._turns if t.reply]
        return max(done, key=lambda t: t.replied).reply if done else ""

    def answers_a_question(self, turn: Turn) -> bool:
        """Whether the expert has just asked the user something, so that this turn is the answer."""
        before = self._before(turn)
        if not before or before[-1].source is not Source.EXPERT:
            return False
        asked = before[-1].reply.rstrip().endswith(("?", "？", "か。", "か"))
        return asked and time.monotonic() - before[-1].replied < _STILL_WAITING

    def messages(self, turn: Turn, turns: int | None = None) -> list[dict[str, str]]:
        """The turns answered before this one, then what the user said in it."""
        before = self._before(turn)
        chosen = before if turns is None else before[len(before) - min(turns, len(before)) :]
        lines: list[dict[str, str]] = []
        for past in chosen:
            lines += [{"role": "user", "content": past.user}, {"role": "assistant", "content": past.reply}]
        return [*lines, {"role": "user", "content": turn.user}]

    def _before(self, turn: Turn) -> list[Turn]:
        return [t for t in self._turns if t.id < turn.id and t.reply]
