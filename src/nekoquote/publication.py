"""持有 state.lock 时发布已通过回放的语录数据，进程中断后按清单恢复。"""

import json
import shutil
from pathlib import Path

from src.atomic_json import write_json

MOVE_JOURNAL = "month_moves.json"

_TARGETS = frozenset(
    {
        "lua_base",
        "lua_base.complete",
        "lua",
        "lua_live",
        "deploy_receipts.json",
        "chain_pending.json",
        MOVE_JOURNAL,
        "main.lua",
        "zh.json",
        "tweets.json",
    }
)


def recover(data: Path) -> None:
    """清单还在即未提交；清单删除是提交点。恢复本身也可重复执行。"""
    backup = data / ".pull-backup"
    if not backup.exists():
        return
    manifest = backup / "manifest.json"
    if manifest.exists():
        existed = json.loads(manifest.read_text(encoding="utf-8"))
        if (
            not isinstance(existed, dict)
            or not existed.keys() <= _TARGETS
            or not all(type(v) is bool for v in existed.values())
        ):
            raise ValueError("语录回写恢复清单无效，请人工检查备份")
        for name, had_old in existed.items():
            target, old = data / name, backup / name
            if had_old and not old.exists():
                if not target.exists():
                    raise RuntimeError(f"找不到语录回写备份：{name}")
                continue
            if target.exists():
                target.replace(backup / (name + ".discard"))
            if had_old:
                old.replace(target)
        manifest.unlink()
    shutil.rmtree(backup)


def publish(
    data: Path, stage: Path, names: tuple[str, ...], *, finish_move: bool = False
) -> None:
    """先备份每个旧目标再换入新目标，失败回滚；不要把备份放在临时目录中。"""
    # 跨月迁移记录与新基线在同一次提交中核销；回滚时一并放回。
    targets = (*names, MOVE_JOURNAL) if finish_move else names
    if not set(targets) <= _TARGETS or len(targets) != len(set(targets)):
        raise ValueError("语录回写目标无效")
    backup = data / ".pull-backup"
    backup.mkdir()
    manifest = backup / "manifest.json"
    existed = {name: (data / name).exists() for name in targets}
    write_json(manifest, existed)
    try:
        for name, had_old in existed.items():
            target = data / name
            if had_old:
                target.replace(backup / name)
            if name in names:
                (stage / name).replace(target)
        manifest.unlink()
    finally:
        recover(data)
