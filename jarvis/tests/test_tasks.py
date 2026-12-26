import asyncio
from collections.abc import Awaitable, Callable

from jarvis.core.tasks import Task, TaskManager, TaskStatus, WorkFailed


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def now(task: Task) -> TaskStatus:
    await settle()
    return task.status


async def test_running_only_once_the_work_says_so() -> None:
    go, end = asyncio.Event(), asyncio.Event()

    async def work(task: Task) -> None:
        await go.wait()
        task.began()
        await end.wait()

    task = TaskManager().submit("仕事", work)
    assert await now(task) is TaskStatus.STARTING
    go.set()
    assert await task.outcome_of_start(1) is TaskStatus.RUNNING
    end.set()
    assert await now(task) is TaskStatus.DONE


async def test_outcome_of_start_does_not_wait_forever() -> None:
    async def work(task: Task) -> None:
        await asyncio.sleep(10)

    tasks = TaskManager()
    task = tasks.submit("仕事", work)
    assert await task.outcome_of_start(0.01) is TaskStatus.STARTING
    assert await tasks.cancel_all() == 1


async def test_the_second_waits_for_the_first() -> None:
    ends = [asyncio.Event(), asyncio.Event()]
    order: list[str] = []

    def work(number: int) -> Callable[[Task], Awaitable[None]]:
        async def run(task: Task) -> None:
            task.began()
            order.append(task.title)
            await ends[number].wait()

        return run

    tasks = TaskManager()
    first, second = tasks.submit("一", work(0)), tasks.submit("二", work(1))
    assert await first.outcome_of_start(1) is TaskStatus.RUNNING
    assert await second.outcome_of_start(1) is TaskStatus.QUEUED
    assert tasks.active == [first, second]
    ends[0].set()
    assert await now(second) is TaskStatus.RUNNING
    ends[1].set()
    await settle()
    assert order == ["一", "二"]
    assert tasks.active == []


async def test_failures_do_not_block_what_waits() -> None:
    async def fails(task: Task) -> None:
        raise WorkFailed

    async def crashes(task: Task) -> None:
        raise RuntimeError("unexpected")

    async def works(task: Task) -> None:
        task.began()

    tasks = TaskManager()
    done = [tasks.submit(str(n), work) for n, work in enumerate((fails, crashes, works))]
    await asyncio.sleep(0.01)
    assert [t.status for t in done] == [TaskStatus.FAILED, TaskStatus.FAILED, TaskStatus.DONE]


async def test_cancel_all_ends_what_runs_and_what_waits() -> None:
    cleaned_up = []

    async def work(task: Task) -> None:
        task.began()
        try:
            await asyncio.sleep(10)
        finally:
            cleaned_up.append(task.title)

    tasks = TaskManager()
    done = [tasks.submit(name, work) for name in ("一", "二", "三")]
    await settle()
    assert await tasks.cancel_all() == 3
    assert [t.status for t in done] == [TaskStatus.CANCELLED] * 3
    assert cleaned_up == ["一"]
    # The slot is free again.
    again = tasks.submit("四", work)
    assert await again.outcome_of_start(1) is TaskStatus.RUNNING
    await tasks.cancel_all()


async def test_changes_are_reported() -> None:
    seen: list[tuple[TaskStatus, bool]] = []
    tasks = TaskManager(on_change=lambda: seen.append((task.status, task.producing)))

    async def work(task: Task) -> None:
        task.began()
        task.produces()
        task.produces()

    task = Task(0, "", lambda: None)
    task = tasks.submit("仕事", work)
    await settle()
    assert seen[-3:] == [(TaskStatus.RUNNING, False), (TaskStatus.RUNNING, True), (TaskStatus.DONE, True)]
