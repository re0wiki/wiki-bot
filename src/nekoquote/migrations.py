"""跨月迁移：先在所有目标确认副本，再从原月撤下，支持双向交换。"""

import json
import shutil
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from src.atomic_json import write_json

from . import bootstrap, build
from .lua_table import parse_table
from .publication import MOVE_JOURNAL, publish


@dataclass(frozen=True)
class Plan:
    before: dict[str, str | None]
    copies: dict[str, str]
    final: dict[str, str]
    base: dict[str, str]

    def save(self, data: Path) -> None:
        # 两端均固定：进程重启后不得拿另一批稿解释暂时的重复条目。
        write_json(path(data), {"before": self.before, "final": self.final})

    def finish(self, data: Path, *, zh: dict | None = None) -> None:
        """所有月表及文档确认后按新归属提交。raw 仍由原文库驱动。"""
        with TemporaryDirectory(prefix=".move-", dir=data) as tmp:
            stage = Path(tmp)
            for name, texts in (("lua_base", self.base), ("lua_live", self.final)):
                shutil.copytree(data / name, stage / name)
                for month, text in texts.items():
                    (stage / name / f"{month}.lua").write_text(text, encoding="utf-8")
            targets = ["lua_base", "lua_live", "lua_base.complete"]
            if (data / "lua").is_dir():
                shutil.copytree(data / "lua", stage / "lua")
                for month, text in self.final.items():
                    (stage / "lua" / f"{month}.lua").write_text(text, encoding="utf-8")
                targets.append("lua")
            if zh is not None:
                write_json(stage / "zh.json", zh)
                targets.append("zh.json")
            bootstrap.write_complete(stage / "lua_base", stage / "lua_base.complete")
            publish(data, stage, tuple(targets), finish_move=True)


def path(data: Path) -> Path:
    return data / MOVE_JOURNAL


def _plan(buckets, previous, tables) -> Plan | None:
    outgoing = defaultdict(list)
    destinations = set()
    remaining = {}
    for dest, rows in buckets.items():
        for row in rows:
            src = row["from"]
            if src == dest or src == "raw" or not previous.get(src):
                continue
            if src not in remaining:
                remaining[src] = Counter(
                    tuple(fields) for fields, _ in parse_table(previous[src])
                )
            key = tuple(row["fields"])
            if remaining[src][key]:
                remaining[src][key] -= 1
                outgoing[src].append(row)
                destinations.add(dest)
    if not destinations:
        return None
    months = sorted(destinations | outgoing.keys())
    # 一个目标月也可能同时是源月。第一阶段的临时稿须保留其全部迁出条目。
    copies = build.render_tables(
        {m: buckets[m] + outgoing[m] for m in sorted(destinations)}
    )
    base = build.render_tables(
        {m: [row for row in buckets[m] if row["from"] != "raw"] for m in months}
    )
    return Plan(
        {m: previous.get(m) for m in months},
        copies,
        {m: tables[m] for m in months},
        base,
    )


def prepare(data: Path, buckets, tables, snapshots) -> tuple[Plan | None, dict]:
    """只对有事前记录且与计划完全一致的中间稿，按迁移前的重数校验。"""
    current = {m: text.rstrip("\n") for m, text in snapshots.items()}
    journal = path(data)
    if not journal.exists():
        return _plan(buckets, current, tables), current
    saved = json.loads(journal.read_text(encoding="utf-8"))
    if not isinstance(saved, dict) or not isinstance(saved.get("before"), dict):
        raise TypeError("跨月迁移记录无效")
    before = current.copy()
    for month, text in saved["before"].items():
        if text is None:
            before.pop(month, None)
        elif isinstance(text, str):
            before[month] = text
        else:
            raise ValueError("跨月迁移基线无效")
    plan = _plan(buckets, before, tables)
    if not plan or saved != {"before": plan.before, "final": plan.final}:
        raise ValueError("跨月迁移未完成且输入已变，请先核对原批次")
    from .pull_wiki import rule_only_tq_replay

    for month, original in plan.before.items():
        stages = [plan.final[month].rstrip("\n")]
        allowed = {original, *stages}
        if month in plan.copies:
            stage = plan.copies[month].rstrip("\n")
            allowed.add(stage)
            stages.append(stage)
        value = current.get(month)
        if value in allowed:
            continue
        # 已读回并落盘的阶段稿回执可能已被常驻 fix:translation 纯归一；只放行
        # 整表等于阶段稿规则重放的文本，非纯规则/人工混入一律拒绝。
        if value is not None and any(
            rule_only_tq_replay(stage, value) for stage in stages
        ):
            continue
        raise ValueError(f"{month} 未确认的跨月迁移变动")
    return plan, before
