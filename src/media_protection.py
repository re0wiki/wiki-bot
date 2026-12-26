"""媒体文件名保护区间（图库首字段、文件链接目标、图片/封面参数裸文件名）。

纯离线、等长坐标：先在 active_text（注释与 nowiki 等等长遮罩）上定位，返回的
区间直接对应原始源码索引。user-fixes 的相关规则与 re0_gallery 图注规范化共用
同一套区间，不依赖文件扩展名识别图库文件名。
"""

from bisect import bisect_right
from functools import lru_cache

import regex as re
import wikitextparser as wtp

from src.wiki_text import active_text

_GALLERY_TOKEN = re.compile(
    r"<gallery\b(?:\s[^>]*)?(?<!/)>|</gallery\s*>", re.IGNORECASE
)
_TABBER_TOKEN = re.compile(r"<tabber\b(?:\s[^>]*)?(?<!/)>|</tabber\s*>", re.IGNORECASE)
_LINK_TOKEN = re.compile(r"\[\[|\]\]")
_FILE_PREFIX = re.compile(
    r"[ \t]*:?[ \t]*(?:File|Image|文件|檔案)[ \t]*:[ \t]*", re.IGNORECASE
)
_BARE_FILENAME_PARAM = re.compile(
    r"(?:\{\{|\|)[ \t]*(?:image|cover)(?:\d+|_[A-Za-z0-9]+)?[ \t]*=[ \t]*"
    r"(?P<val>[^\n|{}\[\]<>]+?)[ \t]*(?=\n|\||\}\}|$)",
    re.IGNORECASE,
)


def _tag_content_spans(masked: str, token_re: re.Pattern[str]) -> list[tuple[int, int]]:
    """闭合标签块的正文区间（不含开闭标签），按位置排序。"""
    stack: list[int] = []
    spans: list[tuple[int, int]] = []
    for m in token_re.finditer(masked):
        if m.group().startswith("</"):
            if stack:
                cs = stack.pop()
                if m.start() > cs:
                    spans.append((cs, m.start()))
        else:
            stack.append(m.end())
    return sorted(spans)


def _gallery_content_spans(masked: str) -> list[tuple[int, int]]:
    """闭合 <gallery> 块的正文区间（不含开闭标签），按位置排序。"""
    return _tag_content_spans(masked, _GALLERY_TOKEN)


def _mask_calls(node: wtp.WikiText) -> str:
    """等长遮住当前层的模板、参数、解析函数和内链；保留分栏分隔符中的 {{!}}。"""
    chars = list(node.string)
    offset = node.span[0]
    for obj in (
        *node.templates,
        *node.parameters,
        *node.parser_functions,
        *node.wikilinks,
    ):
        if obj.string == "{{!}}":
            continue
        start, end = obj.span
        # 不用空白，防止分栏起点越过整个模板落到后面的散文上。
        chars[start - offset : end - offset] = "\0" * (end - start)
    return "".join(chars)


def gallery_markup(text: str) -> tuple[str, list[tuple[int, str]]]:
    """图库同步和分栏翻译共用的外层源码与内层 (原文起点, 正文) 视图。

    只打开字面 tabber 内直接调用的 {{#tag:tabber|正文|属性…}}。两层独立
    匹配，避免跨层配对；正文里的等号是分栏语法，不能取 argument.value。
    """
    parsed = wtp.parse(active_text(text))
    outer = _mask_calls(parsed)
    tabs = _tag_content_spans(outer, _TABBER_TOKEN)
    nested = []
    for func in parsed.parser_functions:
        if func.name.casefold() != "#tag" or func.ancestors():
            continue
        start, end = func.span
        if not any(s <= start and end <= e for s, e in tabs):
            continue
        args = func.arguments
        if len(args) >= 2 and args[0].string[1:].strip().casefold() == "tabber":
            body = args[1]
            nested.append((body.span[0] + 1, _mask_calls(body)[1:]))  # 跳过开头的 |
    return outer, nested


@lru_cache(maxsize=64)
def _tabber_label_positions(text: str) -> frozenset[int]:
    """只认各层的首栏和同层分隔符，排除图库中的同形源码。"""
    outer, nested = gallery_markup(text)
    positions = set()
    for start, end in _tag_content_spans(outer, _TABBER_TOKEN):
        for m in re.finditer(r"(?:\A|\|-\|)\s*", outer[start:end]):
            positions.add(start + m.end())
    for start, body in nested:
        for m in re.finditer(r"(?:\A|\{\{!\}\}-\{\{!\}\})\s*", body):
            positions.add(start + m.end())
    galleries = _gallery_content_spans(active_text(text))
    return frozenset(pos for pos in positions if not _inside_spans(pos, galleries))


def is_tabber_label_pos(text: str, pos: int) -> bool:
    return pos in _tabber_label_positions(text)


def _inside_spans(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(s <= pos < e for s, e in spans)


def _gallery_filename_spans(
    masked: str, gallery_contents: list[tuple[int, int]]
) -> list[tuple[int, int]]:
    """图库每条目首字段（首个同层 | 之前，无 | 则整行；不靠扩展名）。"""
    spans: list[tuple[int, int]] = []
    for cs, ce in gallery_contents:
        pos = cs
        while pos <= ce:
            nl = masked.find("\n", pos, ce)
            seg_end = ce if nl == -1 else nl
            if seg_end > pos and masked[seg_end - 1] == "\r":
                seg_end -= 1
            start = pos
            while start < seg_end and masked[start] in " \t":
                start += 1
            pipe = masked.find("|", start, seg_end)
            end = pipe if pipe != -1 else seg_end
            while end > start and masked[end - 1] in " \t":
                end -= 1
            if end > start and masked[start] != "<":
                spans.append((start, end))
            if nl == -1:
                break
            pos = nl + 1
    return spans


def _file_link_spans(masked: str) -> list[tuple[int, int]]:
    """[[File:...]] / [[Image:...]] 链接目标（仅 | 前目标，图片参数与说明文字不保护）。"""
    spans: list[tuple[int, int]] = []
    link_stack: list[int] = []
    for m in _LINK_TOKEN.finditer(masked):
        if m.group() == "[[":
            link_stack.append(m.start())
        elif link_stack:
            open_pos = link_stack.pop()
            content_start = open_pos + 2
            pm = _FILE_PREFIX.match(masked, content_start, m.start())
            if pm is None:
                continue
            start = pm.end()
            rest = masked[start : m.start()]
            cuts = [
                i for i in (rest.find("|"), rest.find("\n"), rest.find("\r")) if i != -1
            ]
            end = start + min(cuts) if cuts else m.start()
            while end > start and masked[end - 1] in " \t":
                end -= 1
            if end > start and masked[start] != "<":
                spans.append((start, end))
    return spans


def _bare_param_spans(
    masked: str, gallery_contents: list[tuple[int, int]]
) -> list[tuple[int, int]]:
    """信息框/模板中 image、cover（含 image_xxx 等）参数的裸文件名值。"""
    spans: list[tuple[int, int]] = []
    for m in _BARE_FILENAME_PARAM.finditer(masked):
        if _inside_spans(m.start(), gallery_contents):
            continue
        s, e = m.span("val")
        while s < e and masked[s] in " \t\r":
            s += 1
        while e > s and masked[e - 1] in " \t\r":
            e -= 1
        if e > s:
            spans.append((s, e))
    return spans


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """排序并合并重叠或首尾相接的区间。"""
    if not spans:
        return []
    spans.sort()
    merged = [list(spans[0])]
    for s, e in spans[1:]:
        if s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def _compute_spans(masked: str) -> list[tuple[int, int]]:
    gallery_contents = _gallery_content_spans(masked)
    spans = [
        *_gallery_filename_spans(masked, gallery_contents),
        *_file_link_spans(masked),
        *_bare_param_spans(masked, gallery_contents),
    ]
    return _merge_spans(spans)


@lru_cache(maxsize=64)
def _filename_index(text: str) -> tuple[tuple[int, ...], tuple[int, ...]]:
    spans = _compute_spans(active_text(text))
    return tuple(s for s, _ in spans), tuple(e for _, e in spans)


def overlaps_filename(text: str, start: int, end: int) -> bool:
    """[start, end) 是否与任一媒体文件名保护区相交（区间外二分定位）。"""
    starts, ends = _filename_index(text)
    i = bisect_right(starts, start) - 1
    if i >= 0 and start < ends[i]:
        return True
    return i + 1 < len(starts) and starts[i + 1] < end
