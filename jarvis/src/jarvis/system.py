"""What the computer has and how much of it is in use."""

import platform
import shutil
import subprocess
from dataclasses import dataclass

import psutil

MIB = 1024**2


@dataclass(frozen=True)
class Gpu:
    """The first NVIDIA GPU; memory in MiB."""

    name: str
    driver: str
    total: int
    used: int


def gpu() -> Gpu | None:
    program = shutil.which("nvidia-smi")
    if not program:
        return None
    query = "--query-gpu=name,driver_version,memory.total,memory.used"
    try:
        answer = subprocess.run(
            [program, query, "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        name, driver, total, used = (part.strip() for part in answer.stdout.splitlines()[0].split(","))
        return Gpu(name, driver, int(total), int(used))
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def summary() -> str:
    memory = psutil.virtual_memory()
    return (
        f"{platform.system()} {platform.release()} ({platform.version()}) / {platform.processor() or platform.machine()}"
        f" / {psutil.cpu_count(logical=False)} コア {psutil.cpu_count()} スレッド"
        f" / RAM {memory.total / 1024**3:.0f} GB（空き {memory.available / 1024**3:.0f} GB）"
    )


def processes(*names: str) -> list[psutil.Process]:
    """All processes whose program is called like this, with or without .exe."""
    wanted = {name.lower() for name in names}
    return [
        p
        for p in psutil.process_iter(["name"])
        if (p.info["name"] or "").lower().removesuffix(".exe") in wanted
    ]


def memory_of(group: list[psutil.Process]) -> int:
    """The RAM that these processes hold together, in MiB."""
    total = 0
    for process in group:
        try:
            total += process.memory_info().rss
        except psutil.Error:
            continue
    return total // MIB
