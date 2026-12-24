"""同一检出中，按任务串行化常驻循环与独立翻译管线的正式写入。"""

from contextlib import contextmanager
from pathlib import Path

LOCK_PATH = Path(__file__).resolve().parents[1] / ".cache" / "wiki-write.lock"


@contextmanager
def wiki_write_lock():
    """只在实际执行时创建锁；同账号编辑不能单靠 MediaWiki 冲突检查。"""
    from filelock import FileLock

    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(LOCK_PATH, is_singleton=True):
        yield
