"""只读盘点：zh 站模板命名空间全量清单 + 文档/分类覆盖情况。

只读。输出 JSON 到 logs/template_inventory.json。
取数经共享 read_namespace（缺页/缺正文/分页不完整直接抛错，不覆盖旧报告）；
分类成员完整枚举（不设 total 上限截断）；源码判定先经 active_text 掩蔽注释与 nowiki 等标签。
"""

import re
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    _root = str(Path(__file__).resolve().parents[2])
    if _root not in sys.path:
        sys.path.insert(0, _root)

import pywikibot

OUT_JSON = "logs/template_inventory.json"
TEMPLATE_NS = 10

NOINCLUDE_RE = re.compile(r"<noinclude>(.*?)</noinclude>", re.DOTALL | re.IGNORECASE)
ONLYINCLUDE_RE = re.compile(
    r"<onlyinclude>(.*?)</onlyinclude>", re.DOTALL | re.IGNORECASE
)
DOC_HINT_RE = re.compile(r"用法|使用说明|参数|示例|说明|usage", re.IGNORECASE)
REDIRECT_RE = re.compile(r"\s*#\s*(?:redirect|重定向)", re.IGNORECASE)
DOC_CALL_RE = re.compile(
    r"(?<!\{)\{\{(?!\{)\s*(?:(?:Template|模板)\s*:\s*)?Documentation\s*(?=[|}])",
    re.IGNORECASE,
)
NAMED_PARAM_KEY_RE = re.compile(r"^\s*[\w-]+\s*$")


def _active(text: str) -> str:
    from src.wiki_text import active_text

    return active_text(text)


def _title_key(title: str) -> str:
    from src.wiki_text import normalize

    n = normalize(title)
    if ":" in n:
        ns, name = n.split(":", 1)
        if ns.casefold() in ("template", "模板"):
            ns = "Template"
        n = f"{ns}:{name[:1].upper()}{name[1:]}"
    return n


def _category_pattern(site) -> re.Pattern[str]:
    names = {"Category", "分类", "分類"}
    try:
        ns = site.namespaces[14]
    except AttributeError, KeyError, IndexError, TypeError:
        ns = None
    if ns is not None:
        for attr in ("custom_name", "canonical_name"):
            v = getattr(ns, attr, None)
            if isinstance(v, str) and v.strip():
                names.add(v.strip())
        for v in getattr(ns, "aliases", None) or ():
            if isinstance(v, str) and v.strip():
                names.add(v.strip())
    alt = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    # 紧跟 [[ 后匹配命名空间别名，天然排除 [[:Category:...]] 导航链接
    return re.compile(r"\[\[\s*(?:" + alt + r")\s*:\s*([^\]|]+)", re.IGNORECASE)


def extract_doc_call(text: str, active: str | None = None) -> str | None:
    """提取首个活跃 {{Documentation...}} 完整调用（在原文坐标切片，保留参数内原文）。"""
    if active is None:
        active = _active(text)
    m = DOC_CALL_RE.search(active)
    if not m:
        return None
    depth, i, n = 0, m.start(), len(active)
    while i < n:
        if active.startswith("{{{", i):
            depth += 1
            i += 3
        elif active.startswith("{{", i):
            depth += 1
            i += 2
        elif active.startswith("}}}", i):
            depth -= 1
            i += 3
        elif active.startswith("}}", i):
            depth -= 1
            i += 2
        else:
            i += 1
        if depth == 0:
            return text[m.start() : i]
    return None


def _split_top_level(s: str) -> list[str]:
    """按顶层 | 拆分（忽略 {{}}、{{{}}}、[[ ]] 内的管道符）。"""
    parts: list[str] = []
    buf: list[str] = []
    depth_t = depth_l = 0
    i, n = 0, len(s)
    while i < n:
        if s.startswith("{{{", i):
            depth_t += 1
            buf.append("{{{")
            i += 3
        elif s.startswith("{{", i):
            depth_t += 1
            buf.append("{{")
            i += 2
        elif s.startswith("}}}", i):
            depth_t = max(0, depth_t - 1)
            buf.append("}}}")
            i += 3
        elif s.startswith("}}", i):
            depth_t = max(0, depth_t - 1)
            buf.append("}}")
            i += 2
        elif s.startswith("[[", i):
            depth_l += 1
            buf.append("[[")
            i += 2
        elif s.startswith("]]", i):
            depth_l = max(0, depth_l - 1)
            buf.append("]]")
            i += 2
        elif s[i] == "|" and depth_t == 0 and depth_l == 0:
            parts.append("".join(buf))
            buf = []
            i += 1
        else:
            buf.append(s[i])
            i += 1
    parts.append("".join(buf))
    return parts


def parse_doc_params(call: str) -> tuple[bool, str | None]:
    """返回 (是否有非空 content=, 自定义文档页第 1 参数原文或 None)。"""
    inner = call[2:-2] if call.startswith("{{") and call.endswith("}}") else call
    parts = _split_top_level(inner)[1:]
    has_content = False
    named_one: str | None = None
    positional: list[str] = []
    for part in parts:
        key, eq, val = part.partition("=")
        if eq and NAMED_PARAM_KEY_RE.match(key):
            k = key.strip()
            if k.casefold() == "content" and val.strip():
                has_content = True
            elif k == "1":
                named_one = val.strip()
        else:
            positional.append(part.strip())
    one = named_one or next((p for p in positional if p), None)
    return has_content, one


def doc_content_param(call: str | None) -> bool:
    """{{Documentation}} 调用是否带了非空 content= 参数（不含后续其他参数）。"""
    return parse_doc_params(call)[0] if call else False


def _resolve_doc_page(one_param: str) -> str:
    raw = one_param.strip().lstrip(":").strip()
    if ":" in raw.split("/", 1)[0]:
        return re.sub(
            r"^(?:template|模板)\s*:\s*", "Template:", raw, flags=re.IGNORECASE
        )
    return "Template:" + raw


def _cat_members(site, cat_title: str) -> tuple[list[str], list[str]]:
    cat = pywikibot.Category(site, cat_title)
    members, subcats = [], []
    for m in cat.members():
        if m.namespace() == 14:
            subcats.append(m.title())
        else:
            members.append(m.title())
    return sorted(members), sorted(subcats)


def main(out_path: str | Path | None = None, *, site=None) -> dict[str, Any]:
    from src.atomic_json import write_json
    from src.wiki_read import page_text, read_namespace

    if site is None:
        site = pywikibot.Site("zh", "re0")
    out_path = Path(OUT_JSON if out_path is None else out_path)

    raw_pages = read_namespace(site, TEMPLATE_NS, categories=True)
    pages: dict[str, dict[str, Any]] = {}
    for key, page in raw_pages.items():
        title = str(page.get("title") or key)
        cats = [
            str(c["title"]) if isinstance(c, dict) else str(c)
            for c in page.get("categories", [])
        ]
        pages[title] = {"text": page_text(page), "categories": cats}

    print(f"模板命名空间总页面数: {len(pages)}")

    tops = {t: v for t, v in pages.items() if "/" not in t.split(":", 1)[1]}
    subs = {t: v for t, v in pages.items() if "/" in t.split(":", 1)[1]}
    print(f"顶层模板: {len(tops)}  子页: {len(subs)}")

    doc_subpage_keys = {_title_key(t) for t in subs if t.rsplit("/", 1)[1] == "doc"}
    print(f"/doc 子页: {len(doc_subpage_keys)}")

    cat_re = _category_pattern(site)
    existing_keys = {_title_key(t) for t in pages}
    inventory: dict[str, dict[str, Any]] = {}
    for title, v in tops.items():
        text = v["text"]
        active = _active(text)
        noincludes = "".join(NOINCLUDE_RE.findall(active))
        outside_ni = NOINCLUDE_RE.sub("", active)
        # 有 <onlyinclude> 时仅 onlyinclude 内会转置；否则 noinclude 外都会转置
        only_blocks = ONLYINCLUDE_RE.findall(outside_ni)
        transcluded = "".join(only_blocks) if only_blocks else outside_ni

        cats_all = [c.strip() for c in cat_re.findall(active)]
        cats_ni = [c.strip() for c in cat_re.findall(noincludes)]
        cats_transcluded = [c.strip() for c in cat_re.findall(transcluded)]

        has_doc_page = _title_key(f"{title}/doc") in doc_subpage_keys
        doc_call = extract_doc_call(text, active)
        via_content, one_param = (
            parse_doc_params(doc_call) if doc_call else (False, None)
        )
        shared_page = _resolve_doc_page(one_param) if one_param else None
        has_shared_doc = bool(shared_page and _title_key(shared_page) in existing_keys)
        inline_doc = bool(DOC_HINT_RE.search(noincludes))
        is_redirect = bool(REDIRECT_RE.match(active))
        inventory[title] = {
            "len": len(text),
            "categories_from_api": v["categories"],
            "cats_in_wikitext": cats_all,
            "cats_in_noinclude": cats_ni,
            # 实际会随模板转置到引用页的分类（onlyinclude/noinclude 综合判定）
            "cats_leaked_outside_noinclude": cats_transcluded,
            "has_doc_subpage": has_doc_page,
            "uses_Documentation_tpl": doc_call is not None,
            # {{Documentation|content=...}}：文档内联在参数里，无需 /doc 子页
            "doc_via_content_param": via_content,
            # {{Documentation|某页}}：引用其他已存在的文档页（共享文档）
            "shared_doc_page": shared_page,
            "has_shared_doc": has_shared_doc,
            "inline_doc_in_noinclude": inline_doc,
            # MediaWiki 重定向 magic word 本地化：en=#redirect，zh=#重定向
            "is_redirect": is_redirect,
            "has_any_doc": (
                has_doc_page or via_content or has_shared_doc or inline_doc
            ),
        }

    tpl_cat_members, tpl_cat_subcats = _cat_members(site, "Category:模板")
    subcat_detail = {}
    for sc in tpl_cat_subcats:
        m, _ = _cat_members(site, sc)
        subcat_detail[sc] = m

    result = {
        "n_template_ns_pages": len(pages),
        "n_top_templates": len(tops),
        "n_subpages": len(subs),
        "inventory": inventory,
        "subpages_all": sorted(subs),
        "category_模板": {"members": tpl_cat_members, "subcats": tpl_cat_subcats},
        "subcat_members": subcat_detail,
    }
    write_json(out_path, result, indent=1)

    # ── 摘要统计（文档覆盖只统计非重定向顶层模板）──────────────
    nonred = {t: v for t, v in inventory.items() if not v["is_redirect"]}
    n_redirect = len(inventory) - len(nonred)
    n_doc = sum(1 for v in nonred.values() if v["has_doc_subpage"])
    n_via_content = sum(
        1
        for v in nonred.values()
        if v["doc_via_content_param"] and not v["has_doc_subpage"]
    )
    n_shared = sum(
        1
        for v in nonred.values()
        if v["has_shared_doc"]
        and not v["has_doc_subpage"]
        and not v["doc_via_content_param"]
    )
    n_inline = sum(
        1
        for v in nonred.values()
        if v["inline_doc_in_noinclude"]
        and not v["has_doc_subpage"]
        and not v["doc_via_content_param"]
        and not v["has_shared_doc"]
    )
    n_any_doc = sum(1 for v in nonred.values() if v["has_any_doc"])
    phantom = [
        t
        for t, v in nonred.items()
        if v["uses_Documentation_tpl"]
        and not v["has_doc_subpage"]
        and not v["doc_via_content_param"]
        and not v["has_shared_doc"]
    ]
    n_categorized = sum(1 for v in inventory.values() if v["cats_in_wikitext"])
    n_leak = sum(1 for v in inventory.values() if v["cats_leaked_outside_noinclude"])

    print("\n===== 摘要（文档覆盖按非重定向模板统计）=====")
    print(f"顶层模板             : {len(tops)}")
    print(f"  其中重定向         : {n_redirect}")
    print(f"非重定向模板         : {len(nonred)}")
    print(f"  /doc 子页文档      : {n_doc}")
    print(f"  Documentation 内联 : {n_via_content}（content= 参数）")
    print(f"  Documentation 共享页: {n_shared}（引用其他已存在文档页）")
    print(f"  noinclude 内联文档 : {n_inline}")
    print(f"  有任何文档         : {n_any_doc}")
    print(f"  缺任何文档         : {len(nonred) - n_any_doc}")
    if phantom:
        print(
            f"  空调 Documentation : {len(phantom)}（无 /doc、无 content=、无有效共享页）: {phantom}"
        )
    print(f"wikitext 里有分类    : {n_categorized}")
    print(f"分类泄漏(转置到引用页): {n_leak}")
    print(
        f"Category:模板 直属成员: {len(tpl_cat_members)}, 子分类: {len(tpl_cat_subcats)}"
    )
    return result


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    main()
