"""fix:translation 的链接目标/模板名结构保护与 NekoQuote Lua 原文字段异常（纯离线）。

模板型译名（替换结果含 ``{{``）只阻止改写普通内链目标和模板名，链接显示文本、
模板参数与正文照常归一；纯文本译名的改链与模板名归一不受影响。
"""

from bisect import bisect_right
from functools import lru_cache

import regex as re

from src.wiki_text import active_text

# 供 replace.py 以 re.IGNORECASE 编译为 inside 异常：
# jt/jq 字段值支持单/双引号短字符串（含反斜杠转义，不跨未转义换行，未闭合不吞后续行）
# 与任意等号数的长括号 [=*[...]=*]（按等号数配对闭合，跨行也不误挡相邻字段）。
# 字段名边界排除 myjt、jqx 与 obj.jt 等非本字段写法；中文 t/q 字段不在其中。
_LUA_SINGLE_QUOTED = r"'(?:[^'\\\r\n]|\\[\s\S])*'"
LUA_JA_FIELD_EXCEPTION = (
    r"(?<![A-Za-z0-9_.])(?:jq|jt)[ \t]*=[ \t]*"
    r"(?:"
    r'"(?:[^"\\\r\n]|\\[\s\S])*"'
    rf"|{_LUA_SINGLE_QUOTED}"
    r"|\[(=*)\[(?:(?!\]\1\])[\s\S])*\]\1\]"
    r")"
)
_LUA_SINGLE_TQ = re.compile(
    r"(?<![A-Za-z0-9_.])[tq][ \t]*=[ \t]*" + _LUA_SINGLE_QUOTED, re.I
)


def quote_lua_translation(text: str, start: int, target: str) -> str:
    """只在语录 t/q 的单引号短串内转义译名中的撇号，保留原定界符。"""
    if "'" in target and any(
        m.start() <= start < m.end() for m in _LUA_SINGLE_TQ.finditer(text)
    ):
        return target.replace("'", r"\'")
    return target


# 注释整体跳过，避免注释内的假 [[ / {{ / | 扰乱后续真实结构配对。
_TOKEN_RE = re.compile(r"<!--[\s\S]*?-->|\[\[|\]\]|\{\{|\}\}|\||\n")


@lru_cache(maxsize=64)
def _structural_index(text: str) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """返回普通内链目标与模板名区间的合并排序边界（starts, ends）。

    只用闭合完整的 ``[[...]]`` 与 ``{{...}}``：内链目标止于首个同层 ``|`` 或 ``]]``
    （且不跨裸换行），模板名止于首个同层 ``|`` 或 ``}}``。未闭合结构不产出区间，
    避免把后续正文误算进结构位置。基于 active_text 等长遮罩后的活动源码扫描，
    注释/nowiki 等示例里的半个花括号不会配对到正文结构；结果按文本缓存。
    """
    # 栈项为（预期闭符、内容起点、首个同层管道符的位置）。
    stack: list[tuple[str, int, int | None]] = []
    spans: list[tuple[int, int]] = []
    for m in _TOKEN_RE.finditer(active_text(text)):
        tok = m.group()
        if tok in ("[[", "{{"):
            stack.append(("]]" if tok == "[[" else "}}", m.end(), None))
        elif tok == "|" and stack and stack[-1][2] is None:
            closer, start, _ = stack[-1]
            stack[-1] = closer, start, m.start()
        elif stack and tok == stack[-1][0]:
            _, start, pipe = stack.pop()
            end = pipe if pipe is not None else m.start()
            if end > start:
                spans.append((start, end))
        elif tok == "\n":
            # MediaWiki 普通内链目标不跨未转义换行；未闭合链接随换行作废。
            while stack and stack[-1][0] == "]]":
                stack.pop()

    if not spans:
        return (), ()
    spans.sort()
    merged = [list(spans[0])]
    for s, e in spans[1:]:
        if s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return tuple(s for s, _ in merged), tuple(e for _, e in merged)


def in_structural_target(text: str, start: int, end: int) -> bool:
    """[start, end) 是否与内链目标或模板名区间相交（区间外二分定位，不重扫文本）。"""
    starts, ends = _structural_index(text)
    i = bisect_right(starts, start) - 1
    if i >= 0 and start < ends[i]:
        return True
    return i + 1 < len(starts) and starts[i + 1] < end
