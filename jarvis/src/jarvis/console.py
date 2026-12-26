"""The conversation in a terminal window: what is typed, what is said, and what JARVIS is doing."""

import asyncio
import sys
from collections.abc import AsyncGenerator

from prompt_toolkit import PromptSession, print_formatted_text
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.patch_stdout import patch_stdout

from .core.events import Event, EventBus, JarvisSaid, Problem, State, StateChanged, UserSaid

_JARVIS = "ansicyan"
_USER = "ansigreen"
_NOTE = "ansibrightblack"
_PROBLEM = "ansiyellow"

HELP = """\
文字を入力して Enter      JARVIS に話しかける
何も入力せずに Enter      話している途中なら黙る。そうでなければマイクのオン・オフ
/stop                    話も作業も止める（「ストップ」でも同じ）
/quit                    終了（Ctrl+C でも同じ）"""


class Console:
    def __init__(self, bus: EventBus) -> None:
        self.interactive = sys.stdin.isatty() and sys.stdout.isatty()
        self._state = State.IDLE
        self._session: PromptSession[str] | None = None
        bus.subscribe(self._show)

    def note(self, text: str) -> None:
        self._print((_NOTE, text))

    async def lines(self) -> AsyncGenerator[str]:
        """Each line the user types, until they want to leave."""
        if not self.interactive:
            while line := await asyncio.to_thread(sys.stdin.readline):
                yield line.strip()
            return
        self._session = PromptSession("> ", bottom_toolbar=self._toolbar)
        with patch_stdout():
            while True:
                try:
                    yield (await self._session.prompt_async()).strip()
                except (EOFError, KeyboardInterrupt):
                    return

    def _show(self, event: Event) -> None:
        match event:
            case UserSaid(text=text, by_voice=by_voice):
                # What was typed is on the screen already.
                if by_voice or not self.interactive:
                    self._print((_USER, "あなた  "), ("", text))
            case JarvisSaid(text=text, first=first):
                self._print((_JARVIS, "JARVIS  " if first else "        "), ("", text))
            case Problem(text=text):
                self._print((_PROBLEM, f"[!] {text}"))
            case StateChanged(state=state):
                self._state = state
                if self._session:
                    self._session.app.invalidate()

    def _toolbar(self) -> str:
        return f" {self._state}   Enter: マイク切替・黙る   /help   /quit"

    def _print(self, *parts: tuple[str, str]) -> None:
        if self.interactive:
            print_formatted_text(FormattedText(parts))
        else:
            print("".join(text for _, text in parts), flush=True)
