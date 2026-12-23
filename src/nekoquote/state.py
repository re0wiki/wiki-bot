"""NekoQuote 共享状态：全链待完成标记、跨进程锁与原子 JSON 写入。"""

import os
from contextlib import contextmanager, nullcontext
from pathlib import Path

from filelock import FileLock

from src.atomic_json import write_json

from . import DATA
from .publication import recover

__all__ = ["PENDING", "clear_pending", "mark_pending", "state_lock", "write_json"]

PENDING = DATA / "chain_pending.json"


def mark_pending(path: Path = PENDING, info: dict | None = None) -> None:
    """原子写入待完成标记；旧版 touch 出的空标记同样按存在即待恢复处理。"""
    write_json(path, {} if info is None else info)


def clear_pending(path: Path = PENDING) -> None:
    path.unlink(missing_ok=True)


@contextmanager
def state_lock(data: Path = DATA):
    """串行化共享缓存的读改写、全链和状态提交；同线程嵌套可重入。"""
    data.mkdir(parents=True, exist_ok=True)
    with FileLock(str(data / "state.lock"), is_singleton=True):
        recover(data)
        yield


def stage_lock(data: Path):
    """独立运行时持锁。全链子进程由等待其退出的父进程持有同一把锁。"""
    if os.environ.get("NEKOQUOTE_LOCKED_DATA") == str(data.resolve()):
        return nullcontext()
    return state_lock(data)
