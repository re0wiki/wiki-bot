"""NekoQuote 共享状态：全链待完成标记、跨进程锁与原子 JSON 写入。"""

from pathlib import Path

from filelock import FileLock

from src.atomic_json import write_json

from . import DATA

__all__ = ["PENDING", "clear_pending", "mark_pending", "state_lock", "write_json"]

PENDING = DATA / "chain_pending.json"


def mark_pending(path: Path = PENDING) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


def clear_pending(path: Path = PENDING) -> None:
    path.unlink(missing_ok=True)


def state_lock(data: Path = DATA) -> FileLock:
    """串行化共享缓存的读改写、全链和状态提交。"""
    data.mkdir(parents=True, exist_ok=True)
    return FileLock(str(data / "state.lock"))
