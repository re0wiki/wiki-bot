"""系列导航（Tab/*）与 en 站 Previous/Next 链的一致性审计。只读，匿名可达。

用途：en 站新增/合并/拆分系列内容（剧集、漫画话数、短篇、音乐）后，
zh 侧的 Tab 覆盖不会自动跟随——本工具产出待办清单。用法与背景见
.agents/skills/series-nav-sync/SKILL.md。

三项检查：
1. 覆盖（coverage）：en 每个 previous/next 目标的 zh 对应页，必须出现在
   该页 {{Tab/…}} 的链接集合内（分层 Tab 两跳判定：本页 Tab 链接的季/章
   总页自带下一层 Tab）。
2. 自身条目（self-entry）：已挂 Tab 的页必须出现在其 Tab 的活链接集内
   （注释里的占位暂存条目不算列出）。
3. 拆分对应（splits）：zh 前/中/后篇拆分页与 en Part N 结构一一对应
   （篇数一致、前→Part 1、中→Part 2、后→末位 Part）。

注意：en→zh 映射用 zh 页源码的 [[en:…]] 建立（langlinks 派生表不可靠）；
参数值匹配用 [ \\t]* 而非 \\s*（\\s 吃换行，空值行会吞下一行）。
子页（zh 标题与 en 链接均含 /）自身 en 页无 prev/next 时，取 en 根页
（主页面）的 prev/next、目标加相同子页后缀——短篇集第14卷/梗概 的链 =
短篇集卷链 + /Synopsis；自身带 prev/next 的子页（合集故事子页的故事链）
仍以自身为准。
"""

import re
import sys
from collections import defaultdict
from pathlib import Path

import pywikibot

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.wiki_read import page_text, query_pages, read_namespace
from src.wiki_text import active_text, en_title, normalize

RE_LINK = re.compile(r"\[\[([^\]|#]+)")
RE_TAB_CALL = re.compile(
    r"\{\{\s*(?:(?:Template|模板)\s*:\s*)?Tab/([^}|]+)", re.IGNORECASE
)
RE_SPLIT = re.compile(
    r"^(.*?)(（前篇）|（中篇）|（后篇）|（後篇）|前篇|中篇|后篇|後篇)$"
)
RE_PART = re.compile(r"^(.*?)\s+Part\s+(\d+)$")
RE_DIRECT_PARAM = re.compile(r"^[ \t\r\n]*(previous|next)[ \t]*=", re.IGNORECASE)
_BRACE_RE = re.compile(r"\{\{|\}\}")
_SEG_TOK_RE = re.compile(r"\{\{|\}\}|\[\[|\]\]|\|")
RE_NON_COMMENT_DISABLED = re.compile(
    r"<(?P<tag>nowiki|pre|source|syntaxhighlight|math|code)\b[^>]*?"
    r"(?:/\s*>|>.*?(?:</(?P=tag)\s*>|\Z))",
    re.IGNORECASE | re.DOTALL,
)
_RE_NOINCLUDE = re.compile(
    r"<noinclude\b[^>]*?(?:/\s*>|>.*?(?:</noinclude\s*>|\Z))",
    re.IGNORECASE | re.DOTALL,
)
_RE_ONLYINCLUDE = re.compile(
    r"<onlyinclude\b(?![^>]*?/\s*>)[^>]*?>(?P<body>.*?)</onlyinclude\s*>",
    re.IGNORECASE | re.DOTALL,
)
_RE_INCLUDETAG = re.compile(r"</?includeonly\b[^>]*?>", re.IGNORECASE)
# 严格整行占位：整行全为注释、恰好一个注释包裹单条目，可带 <!--暂未搬运--> 类前注
RE_PLACEHOLDER = re.compile(
    r"^[ \t]*(?:<!--[^\[>]*?-->[ \t]*)*"
    r"<!--(?P<entry>\|\[\[(?P<link>[^\]|]+)(?:\|(?P<disp>[^\]]*))?\]\])-->"
    r"[ \t]*$"
)

# en 站信息框模板名（另认 Infobox* 前缀与 Re:Zero … Manga；navbox/navigation 一律排除）
_EN_INFOBOX_NAMES = {
    "character",
    "anime",
    "music",
    "av",
    "re:zero anime",
    "re:zero episode",
    "re:zero light novel volumes",
    "re:zero manga volumes",
    "re:zero bd",
    "re:zero game",
    "bond of ice",
    "bonds of ice",
}

# 拆分后缀 → 期望的 Part 序号（-1 = 末位）
SUFFIX_ORDER = {
    "（前篇）": 1,
    "前篇": 1,
    "（中篇）": 2,
    "中篇": 2,
    "（后篇）": -1,
    "（後篇）": -1,
    "后篇": -1,
    "後篇": -1,
}


def norm(t: str) -> str:
    return normalize(t) if t and t.strip() else ""


def chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i : i + n]


def tab_template_title(tab: str) -> str:
    """接受 'LN'、'Tab/LN'、'Template:Tab/LN' 或 '模板:Tab/LN'，返回完整模板标题。"""
    t = re.sub(r"^(?:Template|模板)\s*:\s*", "", tab.strip(), flags=re.IGNORECASE)
    if not t.lower().startswith("tab/"):
        t = f"Tab/{t}"
    return f"Template:{t}"


def brace_spans(s: str) -> list[tuple[int, int, int, int]]:
    """匹配的 {{...}} 区间 (start, inner_start, inner_end, end)，按栈精确配对。"""
    stack: list[int] = []
    spans = []
    for m in _BRACE_RE.finditer(s):
        if m.group() == "{{":
            stack.append(m.start())
        elif stack:
            start = stack.pop()
            spans.append((start, start + 2, m.start(), m.end()))
    return spans


def split_top_level(s: str) -> list[tuple[int, int]]:
    """按深度 0 的 | 切分（跳过 {{}} 与 [[]] 内部），返回相对切片区间列表。"""
    parts = []
    start = 0
    depth = 0
    link_depth = 0
    for m in _SEG_TOK_RE.finditer(s):
        tok = m.group()
        if tok == "{{":
            depth += 1
        elif tok == "}}":
            if depth > 0:
                depth -= 1
        elif tok == "[[":
            link_depth += 1
        elif tok == "]]":
            if link_depth > 0:
                link_depth -= 1
        elif depth == 0 and link_depth == 0:
            parts.append((start, m.start()))
            start = m.end()
    parts.append((start, len(s)))
    return parts


def template_name(s: str, span: tuple[int, int, int, int]) -> str:
    _, inner_start, inner_end, _ = span
    inner = s[inner_start:inner_end]
    first = split_top_level(inner)[0]
    return inner[first[0] : first[1]].strip()


def mask_non_comment_disabled(text: str) -> str:
    """掩蔽 nowiki/pre/source 等禁用区但保留 HTML 注释（坐标、换行不变）。"""
    return RE_NON_COMMENT_DISABLED.sub(lambda m: re.sub(r"[^\r\n]", " ", m[0]), text)


def _blank_spans(s: str, spans) -> str:
    chars = list(s)
    for a, b in spans:
        for i in range(a, b):
            if chars[i] not in "\r\n":
                chars[i] = " "
    return "".join(chars)


def mask_non_transcluded(text: str, *, keep_comments: bool = False) -> str:
    """掩蔽转置到引用页时不可见的区域（长度、坐标、换行不变）。

    不可见：nowiki/pre 等禁用区、<noinclude> 块（keep_comments=False 时含 HTML 注释）；
    有配对 <onlyinclude>…</onlyinclude> 时，其体外内容同样不转置、一并掩蔽。
    <includeonly> 体内内容会转置而保留（仅掩标签本身）。标签边界在剥除注释与
    禁用区的视图上定位，注释/nowiki 里的假标签不干扰判定。
    """
    base = mask_non_comment_disabled(text) if keep_comments else active_text(text)
    structural = active_text(text)
    noinc = [(m.start(), m.end()) for m in _RE_NOINCLUDE.finditer(structural)]
    structural = _blank_spans(structural, noinc)
    only = [
        (m.start("body"), m.end("body")) for m in _RE_ONLYINCLUDE.finditer(structural)
    ]
    inc_tags = [(m.start(), m.end()) for m in _RE_INCLUDETAG.finditer(structural)]
    out = _blank_spans(base, noinc + inc_tags)
    if only:
        keep = bytearray(len(out))
        for a, b in only:
            keep[a:b] = b"\x01" * (b - a)
        out = "".join(
            ch if (keep[i] or ch in "\r\n") else " " for i, ch in enumerate(out)
        )
    return out


def transcluded_text(text: str) -> str:
    """转置到引用页后可见的活跃文本视图（注释、noinclude、禁用区等已掩蔽）。"""
    return mask_non_transcluded(text, keep_comments=False)


def _query_by_request(site, titles, **params) -> dict:
    """query_pages 封装：按原始请求标题（兼容 norm 键）逐一取回，缺响应抛 ValueError。"""
    reqs = list(dict.fromkeys(titles))
    if not reqs:
        return {}
    res = query_pages(site, reqs, **params)
    by_norm = {}
    for k, v in res.items():
        by_norm.setdefault(norm(k), v)
    out = {}
    for req in reqs:
        pg = res.get(req)
        if pg is None:
            pg = by_norm.get(norm(req))
        if pg is None:
            raise ValueError(f"查询响应缺少请求页面：{req}")
        out[req] = pg
    return out


def batch_query(site, titles):
    """批量取源码（内部 ≤50 分批），redirects=1 归一到任意跳终态。

    返回 (title->content, redirect_from->to, missing_set)：键均为 norm 标题；
    contents 同时索引请求归一名与终态名；redirs 由请求名归一名直达终态标题；
    missing 同时含请求名与终态名。非 missing 页缺正文抛 ValueError（不当作空串）。
    """
    reqs = [t for t in dict.fromkeys(titles) if t and t.strip()]
    contents, redirs, missing = {}, {}, set()
    if not reqs:
        return contents, redirs, missing
    res = _query_by_request(
        site,
        reqs,
        prop="revisions",
        rvprop="ids|content",
        rvslots="main",
        redirects="1",
    )
    for req in reqs:
        pg = res[req]
        final_raw = pg.get("title")
        if not isinstance(final_raw, str) or not final_raw.strip():
            raise ValueError(f"查询响应缺标题：{req}")
        req_n, final_n = norm(req), norm(final_raw)
        if "missing" in pg:
            missing.add(req_n)
            missing.add(final_n)
            continue
        text = page_text(pg)  # 缺正文抛 ValueError
        contents[final_n] = text
        contents.setdefault(req_n, text)
        if req_n != final_n:
            redirs[req_n] = final_n
    return contents, redirs, missing


def redirect_map(site, titles) -> dict[str, str]:
    """{norm(请求标题): norm(终态标题)}（仅现存非 missing 页；任意跳重定向归终态）。"""
    reqs = sorted({norm(t) for t in titles if t and t.strip()})
    if not reqs:
        return {}
    res = _query_by_request(site, reqs, prop="info", redirects="1")
    out = {}
    for req in reqs:
        pg = res[req]
        if "missing" in pg:
            continue
        title = pg.get("title")
        if not title:
            raise ValueError(f"查询响应缺标题：{req}")
        out[req] = norm(title)
    return out


def exists_batch(site, titles):
    """存在性检查，返回重定向归一后的终态存在标题集（重定向别名本身不算独立存在）。"""
    reqs = sorted({t for t in titles if t and t.strip()})
    existing = set()
    if not reqs:
        return existing
    res = _query_by_request(site, reqs, prop="info", redirects="1")
    for req in reqs:
        pg = res[req]
        if "missing" in pg:
            continue
        if not pg.get("title"):
            raise ValueError(f"查询响应缺标题：{req}")
        existing.add(norm(pg["title"]))
    return existing


def scan_zh(site):
    """扫 zh 主空间全部内容页，返回 (页面信息, en→zh 映射, 拆分词干组)。"""
    pages = {}  # zh_title -> {"en": str, "tabs": set[str]}
    en2zh = {}
    split_groups = defaultdict(dict)  # 词干 -> {后缀: zh_title}
    raw_pages = read_namespace(site, 0, filterredir=False)
    for t, pg in raw_pages.items():
        if "redirect" in pg:
            continue
        text = page_text(pg)
        en_raw = en_title(text)  # 仅活跃 [[en:…]]，剥锚/管道/空白
        en_link = norm(en_raw) if en_raw else ""
        pages[t] = {
            "en": en_link,
            "tabs": {
                norm(x) for x in RE_TAB_CALL.findall(active_text(text)) if x.strip()
            },
        }
        if en_link:
            en2zh.setdefault(en_link, t)
        sm = RE_SPLIT.match(t)
        if sm:
            split_groups[sm.group(1)][sm.group(2)] = t
    return pages, en2zh, split_groups


def _is_infobox_name(name: str) -> bool:
    low = norm(name).lower()
    if low.startswith("template:"):
        low = low.removeprefix("template:").strip()
    if "navbox" in low or "navigation" in low:
        return False
    if "infobox" in low or low in _EN_INFOBOX_NAMES:
        return True
    return low.startswith("re:zero ") and low.endswith(" manga")


def _param_link(value: str) -> str | None:
    """直接参数值里的首个链接目标（内嵌模板如 {{next}} 里的链接不算）。"""
    chars = list(value)
    for s, _, _, e in brace_spans(value):
        for i in range(s, e):
            if chars[i] not in "\r\n":
                chars[i] = " "
    m = RE_LINK.search("".join(chars))
    return norm(m.group(1)) if m and norm(m.group(1)) else None


def _params_in_segments(
    text: str, base: int, segs: list[tuple[int, int]], skip_first: bool
) -> list[tuple[int, str, str]]:
    out = []
    for a, b in segs[1:] if skip_first else segs:
        seg = text[base + a : base + b]
        pm = RE_DIRECT_PARAM.match(seg)
        if not pm:
            continue
        target = _param_link(seg[pm.end() :])
        if target:
            out.append((base + a, pm.group(1).lower(), target))
    return out


def _prevnext_pairs(content: str) -> list[tuple[str, str]]:
    """en 源码提取 (direction, en 目标) 对。

    只认信息框的活跃直接参数（排除注释/nowiki 等禁用区、navbox、嵌套模板内参数、
    参数值内嵌模板）；兼容单测在模板块外直传裸参数片段的写法。
    """
    masked = active_text(content)
    spans = brace_spans(masked)
    found: list[tuple[int, str, str]] = []
    for span in spans:
        if not _is_infobox_name(template_name(masked, span)):
            continue
        inner = masked[span[1] : span[2]]
        found.extend(_params_in_segments(masked, span[1], split_top_level(inner), True))

    # 模板块之外的裸参数片段（如 "| next = [[X]]}}" 单测输入）
    bare_chars = list(masked)
    for s, _, _, e in spans:
        for i in range(s, e):
            if bare_chars[i] not in "\r\n":
                bare_chars[i] = " "
    bare = "".join(bare_chars)
    found.extend(_params_in_segments(bare, 0, split_top_level(bare), False))

    found.sort(key=lambda item: item[0])
    pairs, seen = [], set()
    for _, direction, target in found:
        if (direction, target) not in seen:
            seen.add((direction, target))
            pairs.append((direction, target))
    return pairs


def subpage_root(en_link: str) -> tuple[str, str]:
    """en 子页链接拆为 (去首尾空白的根页, 原始后缀)。调用方保证 en_link 含 /。

    根页供 en 查询（去首尾空白）；后缀保留去掉根页空白后的原始子串（含 / 前
    空格，如 "The Dragon Nation / Story 1" → ("The Dragon Nation", " / Story 1")），
    拼到邻居根页标题后仍与原有子页标题写法一致。
    """
    head = en_link.split("/", 1)[0]
    stripped = head.strip()
    return stripped, en_link[len(stripped) :]


def _page_prevnext(zh_title, info, subpages, en_content, resolve):
    """取单页自身 prev/next；为空时按规则回退到 en 根页。"""
    content = en_content.get(resolve(info["en"]))
    pairs = _prevnext_pairs(content) if content is not None else []
    if pairs or zh_title not in subpages:
        return pairs, ""
    root, suffix = subpages[zh_title]
    content = en_content.get(resolve(root))
    pairs = _prevnext_pairs(content) if content is not None else []
    return pairs, suffix


def iter_prevnext(pages, en_content, resolve):
    """逐页 yield (zh_title, direction, en_target)。子页派生规则见模块 docstring。"""
    subpages = {
        t: subpage_root(i["en"])
        for t, i in pages.items()
        if "/" in t and "/" in i["en"]
    }
    for zh_title, info in pages.items():
        if not info["en"]:
            continue
        pairs, suffix = _page_prevnext(zh_title, info, subpages, en_content, resolve)
        for direction, target in pairs:
            yield zh_title, direction, target + suffix


def _make_check(zh_title, direction, en_target, en2zh_r, resolve, en_missing):
    rt = resolve(en_target)
    nt = norm(en_target)
    redlink = nt in en_missing or rt in en_missing or en_target in en_missing
    return {
        "zh_page": zh_title,
        "direction": direction,
        "en_target": en_target,
        "en_target_final": None if redlink else rt,
        "zh_target": en2zh_r.get(rt) or en2zh_r.get(nt) or en2zh_r.get(en_target),
        "en_redlink": redlink,
    }


def _resolve_extra_targets(en_site, checks, en2zh_r, en_missing, known=None) -> None:
    """对未在首批查询集中的 en 目标补查终态与 missing，原地回写 zh_target/en_redlink。"""
    known = known or set()
    extra = sorted(
        {c["en_target"] for c in checks if norm(c["en_target"]) not in known}
    )
    if not extra:
        return
    _, redir2, missing2 = batch_query(en_site, extra)
    en_missing |= missing2
    extra_norms = {norm(t) for t in extra}
    for c in checks:
        nt = norm(c["en_target"])
        if nt not in extra_norms:
            continue
        rt = redir2.get(nt, nt)
        c["zh_target"] = en2zh_r.get(rt) or en2zh_r.get(nt) or c["zh_target"]
        c["en_redlink"] = nt in en_missing or rt in en_missing
        c["en_target_final"] = None if c["en_redlink"] else rt


def collect_checks(en_site, pages, en2zh):
    """从 en 页源码提取 prev/next 目标，逐条反查 zh 对应页。

    同时回写各页 info["en_final"]（自身 [[en:]] 链接经 en 重定向解析后的规范
    终态，缺页/终态缺失为 None），并在每条 check 上保留 en_source_final 与
    en_target_final（目标跳转终态）；en_target 原文仍保留重定向前别名写法。
    """
    sub_roots = {
        subpage_root(i["en"])[0]
        for i in pages.values()
        if i.get("en") and "/" in i["en"]
    }
    initial = set(en2zh) | sub_roots
    en_content, en_redir, en_missing = batch_query(en_site, initial)
    initial_norms = {norm(t) for t in initial}

    def resolve(t):
        return en_redir.get(norm(t), norm(t))

    for info in pages.values():
        en = info.get("en")
        nt = norm(en) if en else ""
        rt = resolve(en) if en else ""
        info["en_final"] = (
            None if (not en or nt in en_missing or rt in en_missing) else rt
        )

    en2zh_r = {norm(k): v for k, v in en2zh.items()}
    for k, v in en2zh.items():
        en2zh_r.setdefault(resolve(k), v)
    checks = [
        _make_check(zh_title, direction, en_target, en2zh_r, resolve, en_missing)
        for zh_title, direction, en_target in iter_prevnext(pages, en_content, resolve)
    ]
    _resolve_extra_targets(en_site, checks, en2zh_r, en_missing, known=initial_norms)
    for c in checks:
        c["en_source_final"] = pages[c["zh_page"]]["en_final"]
    return checks


RE_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


def placeholder_matches(source: str) -> list[re.Match]:
    """可转置范围内的严格整行占位匹配（不含 noinclude、禁用区或 onlyinclude 体外）。"""
    masked = mask_non_transcluded(source, keep_comments=True)
    out = []
    for mline in masked.splitlines():
        m = RE_PLACEHOLDER.match(mline)
        if m:
            out.append(m)
    return out


def _links_in(s: str) -> set[str]:
    return {
        norm(x)
        for x in RE_LINK.findall(s)
        if x.strip() and not norm(x).lower().startswith(("template:", "模板:"))
    }


def link_sets(src: str) -> tuple[set[str], set[str]]:
    """模板源码的 (覆盖/占位链接集, 可转置活链接集)。

    可转置活链接集只含转置到引用页时可见的链接：剥除 HTML 注释、<noinclude> 块、
    nowiki/pre 等禁用区；有 <onlyinclude> 时只取体内，<includeonly> 体内算转置。
    第一集 = 活链接 ∪ 可转置范围内严格整行占位的链接（覆盖判定把合法占位视同
    目标已在册、插入防重也不重复加活条目）；普通说明注释里的链接不冒充占位，
    两集均不计入，<noinclude> 里的链接/占位同样不计入。
    """
    live = _links_in(mask_non_transcluded(src))
    placeholders = {
        norm(m["link"])
        for m in placeholder_matches(src)
        if m["link"].strip()
        and not norm(m["link"]).lower().startswith(("template:", "模板:"))
    }
    return live | placeholders, live


def load_tab_links(zh_site, pages):
    """全部 Tab 模板的链接集（zh 重定向归一到最终目标）。

    返回 (tab_links, tab_links_live, tab_src)：全量/活链接集（语义见
    link_sets）与现存模板源码（键为请求模板完整标题的 norm）。
    """
    all_tabs = set().union(*(i["tabs"] for i in pages.values())) if pages else set()
    contents, _, _ = batch_query(zh_site, {tab_template_title(t) for t in all_tabs})
    tab_src = {}
    tab_links, tab_links_live = {}, {}
    for t in all_tabs:
        full_n = norm(tab_template_title(t))
        src = contents.get(full_n)
        if src is None:
            tab_links[t], tab_links_live[t] = set(), set()
            continue
        tab_src[full_n] = src
        tab_links[t], tab_links_live[t] = link_sets(src)
    all_link_targets = (
        set().union(*tab_links.values(), *tab_links_live.values())
        if tab_links
        else set()
    )
    zh_redir = redirect_map(zh_site, all_link_targets - set(pages.keys()))
    for t in all_tabs:
        tab_links[t] = {zh_redir.get(x, x) for x in tab_links[t]}
        tab_links_live[t] = {zh_redir.get(x, x) for x in tab_links_live[t]}
    return tab_links, tab_links_live, tab_src


def self_entry_missing(pages, tab_links_live, skip=frozenset()):
    """已挂 Tab 但自身不在其活链接集（不含注释占位）的页面清单，skip 除外。"""
    out = []
    for t, info in pages.items():
        if t in skip or not info["tabs"]:
            continue
        live = set().union(*(tab_links_live.get(x, set()) for x in info["tabs"]))
        if t not in live:
            out.append(t)
    return sorted(out)


def _direct_links(page, pages, tab_links) -> set:
    tabs = pages[page]["tabs"]
    return set().union(*(tab_links.get(t, set()) for t in tabs)) if tabs else set()


def _layered_via(page, target, pages, tab_links):
    """两跳分层：本页 Tab 链接的季/章总页，其 Tab 链接集包含 target。"""
    for link in _direct_links(page, pages, tab_links):
        info = pages.get(link)
        if (
            info
            and info["tabs"]
            and target in set().union(*(tab_links.get(t, set()) for t in info["tabs"]))
        ):
            return link
    return None


def _classify_check(c, pages, tab_links):
    if c["en_redlink"]:
        return "na", (c, "en 红链")
    if c["zh_target"] is None:
        return "na", (c, "zh 无对应页")
    if not pages[c["zh_page"]]["tabs"]:
        return "uncovered", (c, "页面无 Tab")
    if c["zh_target"] in _direct_links(c["zh_page"], pages, tab_links):
        return "covered", c
    via = _layered_via(c["zh_page"], c["zh_target"], pages, tab_links)
    if via:
        return "layered", (c, via)
    return "uncovered", (c, "目标不在 Tab 链接集（含两跳）")


def classify_checks(pages, checks, tab_links):
    """逐条判定：直接覆盖 / 分层覆盖（两跳）/ N/A / 未覆盖。"""
    covered, layered, na, uncovered = [], [], [], []
    buckets = {
        "covered": covered,
        "layered": layered,
        "na": na,
        "uncovered": uncovered,
    }
    for c in checks:
        kind, item = _classify_check(c, pages, tab_links)
        buckets[kind].append(item)
    return covered, layered, na, uncovered


def real_split_groups(split_groups, zh_en):
    """过滤假阳性：单成员组且 en 链接非 Part 页 → 后缀属作品名（如 蜜月背后篇）。"""
    return {
        base: members
        for base, members in split_groups.items()
        if len(members) > 1
        or RE_PART.match(zh_en.get(next(iter(members.values())), ""))
    }


def resolve_en_bases(groups, zh_en):
    """每组词干的 en 基名（裸页 en 链接优先，否则取成员链接去 Part 后缀）。"""
    group_en_base = {}
    for base, members in groups.items():
        raw = norm(zh_en.get(base) or "")
        m = RE_PART.match(raw)
        if m:
            en_base = norm(m.group(1))
        elif raw:
            en_base = raw
        else:
            en_base = None
            for zh_t in members.values():
                pm = RE_PART.match(norm(zh_en.get(zh_t) or ""))
                if pm:
                    en_base = norm(pm.group(1))
                    break
        group_en_base[base] = en_base
    return group_en_base


def member_problems(zh_t, suffix, zh_en, en_parts):
    """单个拆分页成员的序号/链接核对。"""
    link = zh_en.get(zh_t)
    if not link:
        return [f"{zh_t} 无 en 链接"]
    m = RE_PART.match(link)
    if not m:
        return [f"{zh_t} 的 en 链接 {link!r} 不是 Part 页"]
    expect = SUFFIX_ORDER.get(suffix)
    if expect is None:
        return [f"{zh_t} 未知拆分后缀 {suffix!r}"]
    part_no = int(m.group(2))
    if expect > 0 and part_no != expect:
        return [f"{zh_t} -> Part {part_no}，期望 Part {expect}"]
    if expect == -1 and en_parts and part_no != max(en_parts):
        return [f"{zh_t} -> Part {part_no}，期望末位 Part {max(en_parts)}"]
    return []


def group_problems(base, members, en_base, en_existing, zh_en):
    """单组词干的全部失配问题。"""
    if not en_base:
        return ["整组无 en 链接"]
    en_base_n = norm(en_base)
    en_parts = sorted(
        {
            int(m.group(2))
            for t in en_existing
            if (m := RE_PART.match(norm(t))) and norm(m.group(1)) == en_base_n
        }
    )
    problems = []
    if not en_parts:
        problems.append(f"en 无 Part 页，zh 却拆成 {len(members)} 篇")
    elif len(members) != len(en_parts):
        problems.append(f"zh 拆 {len(members)} 篇 ≠ en 拆 {len(en_parts)} 篇")
    part_nos = []
    for suffix, zh_t in sorted(members.items()):
        problems.extend(member_problems(zh_t, suffix, zh_en, en_parts))
        m = RE_PART.match(zh_en.get(zh_t) or "")
        if m:
            part_nos.append(int(m.group(2)))
            if norm(m.group(1)) != en_base_n:
                problems.append(
                    f"{zh_t} 的 en Part 基名 {m.group(1)!r} 与本组原作 {en_base_n!r} "
                    "不一致（不同原作不能算同组）"
                )
    if len(part_nos) != len(set(part_nos)):
        problems.append("多名成员指向同一 Part 序号（拆分后缀重复）")
    return problems


def _part_titles_for_base(en_site, en_base: str) -> set[str]:
    """按 en 前缀枚举该基名下现存非重定向 Part 页（norm 标题），不扫全空间。"""
    en_base_n = norm(en_base)
    prefix = f"{en_base} Part "
    out = set()
    for page in en_site.allpages(namespace=0, prefix=prefix, filterredir=False):
        t = norm(page.title())
        m = RE_PART.match(t)
        if m and norm(m.group(1)) == en_base_n:
            out.add(t)
    return out


def check_splits(en_site, pages, split_groups):
    """检查 2：zh 拆分页与 en Part 结构对应。返回 (失配清单, 组数)。"""
    zh_en = {t: i["en"] for t, i in pages.items() if i["en"]}
    groups = real_split_groups(split_groups, zh_en)
    if not groups:
        return [], 0
    group_titles = {t for members in groups.values() for t in members.values()} | set(
        groups
    )
    raw_links = {zh_en[t] for t in group_titles if zh_en.get(t)}
    rmap = redirect_map(en_site, raw_links) if raw_links else {}
    # 成员与裸页 en 链接经重定向归一到终态标题，与 en 现存 Part 集合同口径
    zh_en_r = dict(zh_en)
    for t in group_titles:
        link = zh_en.get(t)
        if link:
            zh_en_r[t] = rmap.get(norm(link), norm(link))
    group_en_base = resolve_en_bases(groups, zh_en_r)

    part_titles_by_base: dict[str, set[str]] = {}
    probe = set()
    for en_base in group_en_base.values():
        if not en_base:
            continue
        bn = norm(en_base)
        if bn not in part_titles_by_base:
            part_titles_by_base[bn] = _part_titles_for_base(en_site, en_base)
        probe |= part_titles_by_base[bn]
    en_existing = exists_batch(en_site, probe)

    mismatches = []
    for base, members in sorted(groups.items()):
        problems = group_problems(
            base, members, group_en_base[base], en_existing, zh_en_r
        )
        if problems:
            mismatches.append((base, problems))
    return mismatches, len(groups)


def main():
    zh = pywikibot.Site("zh", "re0")
    en = pywikibot.Site("en", "re0")

    pages, en2zh, split_groups = scan_zh(zh)
    print(f"zh 主空间内容页 {len(pages)}，带 en 链接 {len(en2zh)}", flush=True)

    checks = collect_checks(en, pages, en2zh)
    tab_links, tab_links_live, _ = load_tab_links(zh, pages)
    covered, layered, na, uncovered = classify_checks(pages, checks, tab_links)
    total = len(checks)
    print(
        f"\n== 覆盖检查：{total} 项 = 直接 {len(covered)} + 分层 {len(layered)} + N/A {len(na)} + 未覆盖 {len(uncovered)} =="
    )
    for c, reason in uncovered:
        print(
            f"  未覆盖 {c['zh_page']}: {c['direction']} en:{c['en_target']} -> zh:{c['zh_target']}（{reason}）"
        )
    for c, reason in na:
        print(f"  N/A {c['zh_page']}: {c['direction']} en:{c['en_target']}（{reason}）")

    self_missing = self_entry_missing(pages, tab_links_live)
    print(f"\n== 自身条目检查：已挂 Tab 但未被列出 {len(self_missing)} 页 ==")
    for t in self_missing:
        print(f"  缺自身条目 {t}（挂 {'、'.join(sorted(pages[t]['tabs']))}）")

    mismatches, n_groups = check_splits(en, pages, split_groups)
    print(f"\n== 拆分对应检查：{n_groups} 组，失配 {len(mismatches)} 组 ==")
    for base, problems in mismatches:
        print(f"  {base}")
        for p in problems:
            print(f"    ✗ {p}")

    if uncovered or self_missing or mismatches:
        raise SystemExit(1)


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    main()
