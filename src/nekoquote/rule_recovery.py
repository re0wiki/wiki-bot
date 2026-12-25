"""跨月阶段稿之间只含 ``t/q`` 差异的结构核对与映射（纯函数）。"""

from .build import emit_table
from .lua_table import parse_table


def only_tq_changes(baseline: str, online: str) -> dict[tuple, tuple] | None:
    """整表逐字段核对除 ``t/q`` 值外完全一致，返回旧条目→新条目映射。

    字段名、定界符、字段顺序及非 ``t/q`` 原文/署名任一变化都返回 ``None``；
    同一旧条目若对应两个不同新条目也返回 ``None``。
    """
    try:
        base_entries = parse_table(baseline)
        online_entries = parse_table(online)
    except TypeError, ValueError:
        return None
    if len(base_entries) != len(online_entries):
        return None
    changes: dict[tuple, tuple] = {}
    for (bf, _), (of, _) in zip(base_entries, online_entries, strict=True):
        if [n for n, _, _ in bf] != [n for n, _, _ in of]:
            return None
        for (bn, bq, br), (on, oq, oraw) in zip(bf, of, strict=True):
            if bn != on or bq != oq:
                return None
            if bn not in ("t", "q") and br != oraw:
                return None
        key, value = tuple(bf), tuple(of)
        if key in changes and changes[key] != value:
            return None
        changes[key] = value
    return changes


def apply_row_changes(target: str, changes: dict[tuple, tuple]) -> str | None:
    """把 ``旧条目→新条目`` 的 t/q 差异套到 ``target`` 中完全对应的行上。"""
    try:
        rows = [fields for fields, _ in parse_table(target)]
    except TypeError, ValueError:
        return None
    mapped = [list(changes.get(tuple(row), row)) for row in rows]
    return emit_table([{"fields": row} for row in mapped])
