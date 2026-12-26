"""模板参数与导航模板清理：活动源码解析 + 原文区间删除。

供 user-fixes.py 的 para / navbox 替换表复用。候选正则只负责圈定单个目标候选，
真正的删除区间由 wikitextparser 在 active_text（保持原文长度与换行）上解析确认，
写回时只返回当前 match 区间内的切片修改，兼容 textlib.replaceExcept 与 re.sub。
"""

from functools import lru_cache

import regex as re
import wikitextparser

from src.wiki_text import active_text

_KEEP_RE = re.compile(r"<!--\s*as-is\s*-->[\s\S]*?<!--\s*/as-is\s*-->")
_TEMPLATE_NS_RE = re.compile(r"^(?:template|模板)\s*:", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")
_LINE_TAIL_NL_RE = re.compile(r"[ \t]*\r?\n?\Z")

# 参数值候选：消耗注释、[[...]]、配对的 {{...}}（递归含多行与内部 |）与普通非管道字符。
# 不在裸换行后续行（非括号包裹的多行文本）自动跨越——那类模糊值交人工核对，不删半截。
_VALUE_UNIT = (
    r"(?:"
    r"<!--[\s\S]*?(?:-->|$)"
    r"|\[\[(?:(?!\]\])[\s\S])*\]\]"
    r"|(?P<tplblk>\{\{(?:[^{}]|(?P>tplblk))*\}\})"
    r"|(?!\{\{|\}\})[^\r\n|]"
    r")*+"
)
PARAM_PATTERN = (
    r"(?m)(?:^[ \t]*)?\|[ \t]*(?:previous|next|name_ja_romaji)[ \t]*="
    + _VALUE_UNIT
    + r"(?:\r?\n|(?=\|)|(?=\}\})|(?=$))"
)

# 候选顶层模板块（含嵌套平衡大括号，可跨行），尾部可选吞一个换行。
NAVBOX_PATTERN = r"(?P<navblk>\{\{(?:[^{}]|(?P>navblk))*\}\})(?:\r?\n)?"


def _norm_name(raw: str) -> str:
    s = _WS_RE.sub(" ", raw.replace("_", " ").strip()).casefold()
    m = _TEMPLATE_NS_RE.match(s)
    if m:
        s = s[m.end() :].strip()
    return s


def _unclosed_opens(masked: str) -> int:
    """活动源码末尾仍未闭合的 {{ 层数（用于给 EOF 未闭合模板补解析副本的闭合）。"""
    stack: list[int] = []
    i = 0
    while i < len(masked) - 1:
        two = masked[i : i + 2]
        if two == "{{":
            stack.append(i)
            i += 2
        elif two == "}}":
            if stack:
                stack.pop()
            i += 2
        else:
            i += 1
    return len(stack)


def _overlaps_spans(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(start < se and end > ss for ss, se in spans)


@lru_cache(maxsize=8)
def _param_spans(text: str) -> tuple[tuple[str, str, int, int], ...]:
    """提取模板直接顶层参数的 (参数名, 所属模板名, 删除起点, 参数终点)。

    删除起点回扩到所在行首（仅当行首到 | 之间全是空白），终点取 wikitextparser
    的 argument.span 末尾（不吞外层 }} 或下一顶层参数）。EOF 未闭合外层模板在
    解析副本尾部补齐 }} 解析，不改动原文，也不把补齐位置写入删除区间。
    """
    masked = active_text(text)
    missing = _unclosed_opens(masked)
    parsed = wikitextparser.parse(masked + "}}" * missing if missing else masked)
    out = []
    for tpl in parsed.templates:
        owner = _norm_name(tpl.name)
        for arg in tpl.arguments:
            s, e = arg.span
            if e > len(text):
                continue
            line_start = text.rfind("\n", 0, s) + 1
            ds = line_start if not text[line_start:s].strip(" \t") else s
            pname = _WS_RE.sub(" ", arg.name.strip()).casefold()
            out.append((pname, owner, ds, e))
    return tuple(out)


def _is_target_param(pname: str, owner: str) -> bool:
    if pname in ("previous", "next"):
        return owner == "infobox" or owner.startswith("infobox ")
    return pname == "name_ja_romaji" and owner == "infobox character"


def remove_para_param(m: re.Match[str]) -> str:
    """替换回调：仅当候选 match 精确覆盖一个目标参数的非空白内容时整段删除。"""
    text = m.string
    start, end = m.span()
    keep_spans = [km.span() for km in _KEEP_RE.finditer(text)]
    if _overlaps_spans(start, end, keep_spans):
        return m.group(0)
    for pname, owner, ds, de in _param_spans(text):
        if not _is_target_param(pname, owner):
            continue
        # 起点必须是解析到的参数起点，值须完整。同行还有前一个参数时保留行尾，
        # 否则下一行会被粘到前值；独占行则连同行尾一起删。
        if ds == start and end <= de and not text[end:de].strip():
            if start and text[start - 1] != "\n":
                return m[0][len(m[0].rstrip("\r\n")) :]
            return ""
    return m.group(0)


@lru_cache(maxsize=8)
def _navbox_spans(text: str) -> tuple[tuple[int, int, bool], ...]:
    """返回页级（非其它模板嵌套内）导航模板调用区间与是否独占一行。"""
    masked = active_text(text)
    parsed = wikitextparser.parse(masked)
    keep_spans = [km.span() for km in _KEEP_RE.finditer(text)]
    out = []
    for tpl in parsed.templates:
        if tpl.ancestors():
            continue
        name = _norm_name(tpl.name)
        if "navbox" not in name and "navigation" not in name:
            continue
        s, e = tpl.span
        if _overlaps_spans(s, e, keep_spans):
            continue
        line_start = text.rfind("\n", 0, s) + 1
        line_end = text.find("\n", e)
        if line_end == -1:
            line_end = len(text)
        alone = not text[line_start:s].strip(" \t\r") and not text[e:line_end].strip(
            " \t\r"
        )
        out.append((s, e, alone))
    return tuple(out)


def remove_navbox_match(m: re.Match[str]) -> str:
    """替换回调：在当前候选模板块内按原文区间删除真正的导航模板调用。"""
    text = m.string
    m_start, m_end = m.span()
    cuts: list[tuple[int, int]] = []
    for s, e, alone in _navbox_spans(text):
        if s < m_start or e > m_end:
            continue
        ds, de = s, e
        # 独占一行的导航模板连同尾部空白/换行一起删，不留空行；贴邻内容只删调用本身。
        if alone and m_end >= e and _LINE_TAIL_NL_RE.fullmatch(text[e:m_end]):
            de = m_end
        cuts.append((ds - m_start, de - m_start))
    if not cuts:
        return m.group(0)
    out = m.group(0)
    for a, b in sorted(set(cuts), reverse=True):
        out = out[:a] + out[b:]
    return out
