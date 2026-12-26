"""What happens inside JARVIS, told to whoever listens: the console now, the iPad HUD later."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

log = logging.getLogger(__name__)


class State(StrEnum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    THINKING = "THINKING"
    GENERATING = "GENERATING"


class Source(StrEnum):
    """Who worded a reply."""

    INSTANT = "instant"
    QUICK = "quick"
    EXPERT = "expert"
    NOTICE = "notice"


@dataclass(frozen=True)
class StateChanged:
    state: State


@dataclass(frozen=True)
class UserSaid:
    turn: int
    text: str
    by_voice: bool


@dataclass(frozen=True)
class JarvisSaid:
    """One sentence, or one line of code. `first` starts a new reply."""

    turn: int
    text: str
    source: Source
    first: bool = True


@dataclass(frozen=True)
class Problem:
    """Something the user should know and can do something about."""

    text: str


type Event = StateChanged | UserSaid | JarvisSaid | Problem


class EventBus:
    def __init__(self) -> None:
        self._listeners: list[Callable[[Event], None]] = []

    def subscribe(self, listener: Callable[[Event], None]) -> None:
        self._listeners.append(listener)

    def publish(self, event: Event) -> None:
        for listener in self._listeners:
            try:
                listener(event)
            except Exception:
                # A broken display must not stop the conversation.
                log.exception("a listener failed on %s", event)
