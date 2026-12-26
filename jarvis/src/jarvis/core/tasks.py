"""Work that goes on while the conversation continues."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from enum import StrEnum

log = logging.getLogger(__name__)


class TaskStatus(StrEnum):
    QUEUED = "queued"
    STARTING = "starting"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


_OVER = (TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.CANCELLED)


class Task:
    """One piece of work. It is RUNNING only once the work itself has said that it began."""

    def __init__(self, id: int, title: str, on_change: Callable[[], None]) -> None:
        self.id = id
        self.title = title
        self.status = TaskStatus.QUEUED
        self.producing = False
        self.created = time.perf_counter()
        self._on_change = on_change
        self._settled = asyncio.Event()

    @property
    def over(self) -> bool:
        return self.status in _OVER

    def began(self) -> None:
        """Called by the work when it has really started."""
        if self.status is TaskStatus.STARTING:
            self._become(TaskStatus.RUNNING)

    def produces(self) -> None:
        """Called by the work when the first part of the result is there."""
        if not self.producing and not self.over:
            self.producing = True
            self._on_change()

    async def outcome_of_start(self, limit: float) -> TaskStatus:
        """Waits until it is known whether the work began, but no longer than the limit."""
        try:
            async with asyncio.timeout(limit):
                await self._settled.wait()
        except TimeoutError:
            log.warning("task %d did not confirm that it began", self.id)
        return self.status

    def _become(self, status: TaskStatus) -> None:
        self.status = status
        if status is not TaskStatus.STARTING:
            self._settled.set()
        self._on_change()


class WorkFailed(Exception):
    """The work ended without a result, and the user has been told."""


class TaskManager:
    """Runs work in the background, `slots` at a time; the rest waits its turn."""

    def __init__(self, slots: int = 1, on_change: Callable[[], None] = lambda: None) -> None:
        self._free = slots
        self._waiting: list[tuple[Task, Callable[[Task], Awaitable[None]]]] = []
        self._running: dict[Task, asyncio.Task[None]] = {}
        self._on_change = on_change
        self._count = 0

    @property
    def active(self) -> list[Task]:
        return [*self._running, *(task for task, _ in self._waiting)]

    def submit(self, title: str, work: Callable[[Task], Awaitable[None]]) -> Task:
        self._count += 1
        task = Task(self._count, title, self._on_change)
        if self._free > 0:
            self._start(task, work)
        else:
            self._waiting.append((task, work))
            task._become(TaskStatus.QUEUED)
        return task

    async def cancel_all(self) -> int:
        """Ends everything, waiting or running; returns how many there were."""
        waiting, self._waiting = self._waiting, []
        for task, _ in waiting:
            task._become(TaskStatus.CANCELLED)
        running = list(self._running.values())
        for job in running:
            job.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        return len(waiting) + len(running)

    def _start(self, task: Task, work: Callable[[Task], Awaitable[None]]) -> None:
        self._free -= 1
        task._become(TaskStatus.STARTING)
        self._running[task] = asyncio.create_task(self._run(task, work), name=f"task-{task.id}")

    async def _run(self, task: Task, work: Callable[[Task], Awaitable[None]]) -> None:
        try:
            await work(task)
            end = TaskStatus.DONE
        except asyncio.CancelledError:
            end = TaskStatus.CANCELLED
        except WorkFailed:
            end = TaskStatus.FAILED
        except Exception:
            log.exception("task %d failed: %s", task.id, task.title)
            end = TaskStatus.FAILED
        self._running.pop(task, None)
        self._free += 1
        task._become(end)
        log.info("task %d %s after %.1f s", task.id, end, time.perf_counter() - task.created)
        if self._waiting:
            self._start(*self._waiting.pop(0))
