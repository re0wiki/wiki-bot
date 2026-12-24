"""round-trip 校验：月表 ⊇ lua_base，且不无证丢失 lua_live 已上线内容。

两端都经严格完整解析（不支持/不完整/损坏直接判失败），再按跨月全局 Counter
比较基线条目多重集；空基线、缺失目录或任一不可解析月表均返回非零。
存在 lua_live 快照时，另按已上线条目核对推 ID、原文（jt/jq）、已有中文（t/q）
与署名；只有补译新增、非空 t/q 归一或 zh.json 中的显式删除标记允许对应变化。
"""

import json
import sys
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from . import DATA, receipts
from .build import STATUS_RE
from .lua_table import field_value, parse_table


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


def main(data: Path | None = None) -> int:
    root = DATA if data is None else data
    base_dir = root / "lua_base"
    dst_dir = root / "lua"
    live_dir = root / "lua_live"
    base_files = sorted(base_dir.glob("*.lua")) if base_dir.is_dir() else []
    dst_files = sorted(dst_dir.glob("*.lua")) if dst_dir.is_dir() else []
    live_files = sorted(live_dir.glob("*.lua")) if live_dir.is_dir() else []

    try:
        # 空月表在 Counter 内没有条目，须额外核对其存在性。
        absent = {f.name for f in base_files} - {f.name for f in dst_files}
        if any(
            not entries_of((base_dir / name).read_text(encoding="utf-8"))
            for name in absent
        ):
            raise ValueError(f"缺失基线空月表：{sorted(absent)}")
        src_counter = _counter_from_files(base_files)
        dst_rows = [
            fields
            for p in dst_files
            for fields, _ in parse_table(p.read_text(encoding="utf-8"))
        ]
        dst_counter = Counter(tuple(row) for row in dst_rows)
        # 回执中的月表文本比 lua_live 更新或同新（已独立读回确认），按月覆盖后再比对，
        # 既不漏掉 /doc 失败期间已上线的增量，也不重复计算同一批条目。
        snapshot_texts = {p.stem: p.read_text(encoding="utf-8") for p in live_files}
        snapshot_texts.update(receipts.load(root))
        live_rows = [
            fields
            for text in snapshot_texts.values()
            for fields, _ in parse_table(text)
        ]
        live_problems = (
            live_losses(
                live_rows,
                dst_rows,
                _load_json_dict(root / "zh.json"),
                _load_json_dict(root / "tweets.json"),
            )
            if snapshot_texts
            else []
        )
    except (OSError, ValueError, TypeError) as exc:
        print(f"月表读取或解析失败：{exc}")
        print("\n校验 失败 ❌")
        return 1

    if not base_files or sum(src_counter.values()) == 0:
        print(
            f"基线为空或缺少月表文件（文件 {len(base_files)}，条目 {sum(src_counter.values())}）"
        )
        print("\n校验 失败 ❌")
        return 1

    print(f"基线 {sum(src_counter.values())}，月表 {sum(dst_counter.values())}")
    missing = src_counter - dst_counter
    extra = dst_counter - src_counter
    print(f"既有缺失 {sum(missing.values())} 种 / 新增（raw）{sum(extra.values())} 条")
    for e, n in list(missing.items())[:5]:
        print(f"  缺失×{n}:", str(e)[:120])
    for message in live_problems[:5]:
        print("  上线快照丢失:", message)
    ok = not missing and not live_problems
    print("\n校验", "通过 ✅" if ok else "失败 ❌")
    return int(not ok)


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    sys.exit(main())
