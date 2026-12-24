"""round-trip 校验：月表 ⊇ lua_base——既有条目零丢失零变形；多出部分 = raw 新推。

两端都经严格完整解析（不支持/不完整/损坏直接判失败），再按跨月全局 Counter
比较基线条目多重集；空基线、缺失目录或任一不可解析月表均返回非零。
"""

import sys
from collections import Counter
from pathlib import Path

from . import DATA
from .lua_table import parse_table


def entries_of(lua: str) -> list[tuple]:
    """严格解析整张月表；任何未消费或非法内容抛 ValueError。"""
    return [tuple(fields) for fields, _ in parse_table(lua)]


def _counter_from_files(files: list[Path]) -> Counter:
    counter: Counter = Counter()
    for f in files:
        counter.update(entries_of(f.read_text(encoding="utf-8")))
    return counter


def main(data: Path | None = None) -> int:
    root = DATA if data is None else data
    base_dir = root / "lua_base"
    dst_dir = root / "lua"
    base_files = sorted(base_dir.glob("*.lua")) if base_dir.is_dir() else []
    dst_files = sorted(dst_dir.glob("*.lua")) if dst_dir.is_dir() else []

    try:
        # 空月表在 Counter 内没有条目，须额外核对其存在性。
        absent = {f.name for f in base_files} - {f.name for f in dst_files}
        if any(
            not entries_of((base_dir / name).read_text(encoding="utf-8"))
            for name in absent
        ):
            raise ValueError(f"缺失基线空月表：{sorted(absent)}")
        src_counter = _counter_from_files(base_files)
        dst_counter = _counter_from_files(dst_files)
    except (OSError, ValueError) as exc:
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
    print("\n校验", "通过 ✅" if not missing else "失败 ❌")
    return int(bool(missing))


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    sys.exit(main())
