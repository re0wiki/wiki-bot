"""NekoQuote 共享状态：全链待完成标记、跨进程锁与原子 JSON 写入。"""

import json
import os
from contextlib import contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from filelock import FileLock

from src.atomic_json import write_json

from . import DATA
from .publication import publish, recover

__all__ = [
    "PENDING",
    "clear_pending",
    "mark_pending",
    "pending_ids",
    "state_lock",
    "store_batch",
    "write_json",
]

PENDING = DATA / "chain_pending.json"


def mark_pending(path: Path = PENDING, info: dict | None = None) -> None:
    """原子写入待完成标记；旧版 touch 出的空标记同样按存在即待恢复处理。"""
    write_json(path, {} if info is None else info)


def store_batch(tw_path: Path, tweets: dict, new: dict[str, str], source: str) -> None:
    """在状态锁内一起提交批次及原文；不能留下只有 ID、无法续跑的断点。"""
    data = tw_path.parent
    updated = tweets | {
        tid: {"text": text, "author": "nezumiironyanko", "src": source}
        for tid, text in new.items()
    }
    with TemporaryDirectory(prefix=".ingress-", dir=data) as tmp:
        stage = Path(tmp)
        mark_pending(stage / PENDING.name, {"ids": sorted(new)})
        write_json(stage / tw_path.name, updated)
        publish(data, stage, (PENDING.name, tw_path.name))


def clear_pending(path: Path = PENDING) -> None:
    path.unlink(missing_ok=True)


def pending_ids(path: Path = PENDING) -> set[str]:
    """读取标记中确证携带的新推 ID；旧版空文件或 ``{}`` 无确证 ID，返回空集。"""
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    if not raw.strip():
        return set()
    try:
        info = json.loads(raw)
    except json.JSONDecodeError:
        return set()
    if not isinstance(info, dict) or not isinstance(info.get("ids"), list):
        return set()
    return {x for x in info["ids"] if isinstance(x, str) and x.isdigit()}


@contextmanager
def state_lock(data: Path = DATA):
    """串行化共享缓存的读改写、全链和状态提交；同线程嵌套可重入。

    仅最外层获锁时在调用方读数据前恢复上次硬中断遗留的暂存换入；同线程嵌套
    与继承锁的子阶段（stage_lock 空上下文）不提前恢复。
    """
    data.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(data / "state.lock"), is_singleton=True)
    with lock:
        recover(data)
        if lock.lock_counter == 1:
            from . import resume

            resume.recover_interrupted(data)
        yield


def stage_lock(data: Path):
    """独立运行时持锁（经 state_lock 在外层先恢复中断现场）。全链子进程由等待其退出的父进程持有同一把锁，不恢复。"""
    if os.environ.get("NEKOQUOTE_LOCKED_DATA") == str(data.resolve()):
        return nullcontext()
    return state_lock(data)
