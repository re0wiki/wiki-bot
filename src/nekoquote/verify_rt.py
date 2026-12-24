"""round-trip 校验：月表 ⊇ lua_base，且不无证丢失 lua_live 已上线内容。

主模块和按月重建的文本须逐字相同，待发 ID 必须已收录。另按跨月全局 Counter
比较基线条目多重集；空基线、缺失目录或任一不可解析月表均返回非零。
存在 lua_live 快照时，另按已上线条目核对推 ID、原文（jt/jq）、已有中文（t/q）
与署名；只有补译新增、非空 t/q 归一或 zh.json 中的显式删除标记允许对应变化。
"""

import json
import sys
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from . import DATA, build, migrations, receipts
from .build import STATUS_RE
from .lua_table import field_value, parse_table
from .state import pending_ids


@lru_cache(maxsize=1)
def translation_rules():
    """常驻 fix:translation 的真实确定性重放器（懒加载并缓存）。"""
    from src.tools.audit_translation_log import _build_replay

    return _build_replay(Counter())


def entries_of(lua: str) -> list[tuple]:
    """严格解析整张月表；任何未消费或非法内容抛 ValueError。"""
    return [tuple(fields) for fields, _ in parse_table(lua)]


def _counter_from_files(files: list[Path]) -> Counter:
    counter: Counter = Counter()
    for f in files:
        counter.update(entries_of(f.read_text(encoding="utf-8")))
    return counter


def _credit(src: str) -> str:
    _, sep, tail = src.partition(" · 译：")
    return sep + tail if sep else ""


def _credit_strip(src: str) -> str:
    return src.partition(" · 译：")[0]


def _entry_key(fields: list) -> tuple:
    src = field_value(fields, "src")
    m = STATUS_RE.search(src)
    if m:
        return ("tid", m.group(1))
    return ("src", _credit_strip(src), field_value(fields, "jt"))


def _tid_of(fields: list) -> str | None:
    m = STATUS_RE.search(field_value(fields, "src"))
    return m.group(1) if m else None


def _compatible_live_entry(old: list, new: list, zh: dict, tw: dict) -> bool:
    if field_value(old, "jt") != field_value(new, "jt"):
        return False
    if field_value(old, "jq") != field_value(new, "jq"):
        return False
    tid = _tid_of(old)
    old_t, new_t = field_value(old, "t"), field_value(new, "t")
    t_deleted = bool(tid and zh.get(tid, {}).get("zh_deleted"))
    if old_t and not new_t and not t_deleted:
        return False
    if (
        old_t
        and new_t
        and not t_deleted
        and _credit(field_value(old, "src")) != _credit(field_value(new, "src"))
    ):
        return False

    old_q, new_q = field_value(old, "q"), field_value(new, "q")
    for previous, current in ((old_t, new_t), (old_q, new_q)):
        if previous and current and previous != current:
            # 本地旧稿也可能有译文与相同署名。只放行可重放的归一；人工修订先 pull。
            replay = translation_rules()
            if replay(previous) != current or replay(current) != current:
                return False
    if old_q and not new_q:
        qid = tw.get(tid, {}).get("reply_to") if tid else None
        if not (qid and zh.get(qid, {}).get("qzh_deleted")):
            return False
    return True


def live_losses(
    live_rows: list[list], dst_rows: list[list], zh: dict, tw: dict
) -> list[str]:
    """返回已上线条目在新稿中无证丢失/变形的描述；空列表表示完整保留。

    先按字段全同做精确配对，再在同 key 内配对允许补译/归一的条目，支持跨月移动
    并保持多重集计数。
    """
    dst_by_key: dict[tuple, list[int]] = defaultdict(list)
    for idx, row in enumerate(dst_rows):
        dst_by_key[_entry_key(row)].append(idx)

    live_groups: dict[tuple, list[list]] = defaultdict(list)
    for row in live_rows:
        live_groups[_entry_key(row)].append(row)

    problems: list[str] = []
    for key, group in live_groups.items():
        pending: list[list] = []
        candidates = list(dst_by_key.get(key, []))
        # 先锁定完全相同的条目，避免影响后续模糊配对的确定性。
        for old in group:
            exact = next(
                (i for i in candidates if tuple(dst_rows[i]) == tuple(old)), None
            )
            if exact is not None:
                candidates.remove(exact)
            else:
                pending.append(old)
        for old in pending:
            match = next(
                (
                    i
                    for i in candidates
                    if _compatible_live_entry(old, dst_rows[i], zh, tw)
                ),
                None,
            )
            if match is None:
                tid = _tid_of(old) or field_value(old, "src")[:40]
                problems.append(f"{tid}: 已上线条目或其中文/原文/署名未保留")
            else:
                candidates.remove(match)
    return problems


def _load_json_dict(path: Path) -> dict:
    if not path.is_file():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise TypeError(f"{path.name} 顶层不是对象")
    return value


def verify(root: Path) -> migrations.Plan | None:
    """按源重建预期产物，再独立核对基线及已发布增量的完整性。"""
    base_files = sorted((root / "lua_base").glob("*.lua"))
    src_counter = _counter_from_files(base_files)
    if not src_counter:
        raise ValueError("基线为空或缺少月表文件")
    if (root / "main.lua").read_text(encoding="utf-8") != build.MAIN:
        raise ValueError("主模块与当前构建器不符")
    buckets, existing, _ = build._load_base_buckets(root)
    build.merge_raw(buckets, existing, data=root)
    expected = build.render_tables(buckets)
    actual = {
        f.stem: f.read_text(encoding="utf-8") for f in (root / "lua").glob("*.lua")
    }
    bad_actual = sorted(m for m in actual if not build.is_enumerable_month(m))
    if bad_actual:
        raise ValueError(f"月表月份超出主模块可枚举范围：{bad_actual}")
    different = sorted(
        m for m in actual.keys() | expected.keys() if actual.get(m) != expected.get(m)
    )
    if different:
        raise ValueError(f"月表与当前源数据逐月重建结果不符：{different}")

    # 实际月份已全数通过枚举范围检查，可按完整可见集合核对重数和待发 ID。
    dst_rows = [fields for text in actual.values() for fields, _ in parse_table(text)]
    dst_counter = Counter(tuple(row) for row in dst_rows)
    missing = src_counter - dst_counter
    print(f"基线 {src_counter.total()}，月表 {dst_counter.total()}")
    if missing:
        raise ValueError(f"缺失基线条目：{missing.total()} 条")
    ids = {i for row in dst_rows for i in STATUS_RE.findall(field_value(row, "src"))}
    if absent := pending_ids(root / "chain_pending.json") - ids:
        raise ValueError(f"本批推文未进入月表：{sorted(absent)[:5]}")

    # 已独立读回的月表优先于待补文档期间滞后的 live，不能重复计数。
    snapshots = {
        p.stem: p.read_text(encoding="utf-8") for p in (root / "lua_live").glob("*.lua")
    }
    snapshots.update(receipts.load(root))
    if lost := (snapshots.keys() | receipts.pending_docs(root)) - actual.keys():
        raise ValueError(f"已发布或待确认的月份缺失：{sorted(lost)}")
    plan, before = migrations.prepare(root, buckets, actual, snapshots)
    if plan is not None:
        plan_months = (
            set(plan.before) | set(plan.copies) | set(plan.final) | set(plan.base)
        )
        bad_plan = sorted(m for m in plan_months if not build.is_enumerable_month(m))
        if bad_plan:
            raise ValueError(f"迁移计划目标月超出可枚举范围：{bad_plan}")
    live_rows = [fields for text in before.values() for fields, _ in parse_table(text)]
    losses = live_losses(
        live_rows,
        dst_rows,
        _load_json_dict(root / "zh.json"),
        _load_json_dict(root / "tweets.json"),
    )
    if losses:
        raise ValueError(f"上线快照丢失：{losses[:5]}")
    return plan


def main(data: Path | None = None) -> int:
    try:
        verify(DATA if data is None else data)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"校验失败：{exc}")
        return 1
    print("校验通过")
    return 0


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    sys.exit(main())
