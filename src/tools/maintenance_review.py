"""整理维护清单与新搬运页：审计链接、按已审修订修正锚点或出队、补分类软重定向。"""

import argparse
import re
from contextlib import nullcontext
from difflib import unified_diff

import pywikibot as pwb
from src import reports
from src.scripts.re0_category import CAT_LINE_RE, _standalone, build_mapping
from src.scripts.re0_transferbot import FOOTER_CATEGORY
from src.template_cleanup import _KEEP_RE
from src.tools.maintenance_links import (
    inspect_interwiki,
    inspect_links,
    read_pages,
    repair_fragments,
)
from src.wiki_cli import check_zh_site
from src.wiki_read import page_text, read_namespace
from src.wiki_text import active_text, en_titles
from src.wiki_write import wiki_write_lock

MARKER = FOOTER_CATEGORY.strip()
QUEUE = MARKER[2:-2]
_QUEUE_LINK = re.compile(
    rf"(?i)\[\[\s*(?:Category|分类|分類)\s*:\s*{re.escape(QUEUE.split(':')[1])}\s*[|\]]"
)
_SOURCE_LINE = re.compile(r"(?im)^\[\[en:([^\[\]|#\n]+)\]\]$")
type Plan = dict[str, tuple[int | None, str]]


def queue_pages(site):
    cat = pwb.Category(site, QUEUE)
    titles = [p.title() for p in cat.members()]
    if len(set(titles)) != len(titles) or len(titles) != cat.categoryinfo["size"]:
        raise RuntimeError("待整理分类成员数不符，请重新取数")
    return read_pages(site, titles)


def selected(pages, approved):
    indexes = {p["revisions"][0]["revid"]: p for p in pages.values() if p["ns"] == 0}
    if len(set(approved)) != len(approved) or set(approved) - indexes.keys():
        raise ValueError(f"修订重复、已变化或已出队：{approved}")
    return {indexes[r]["title"]: indexes[r] for r in approved}


def anchor_plan(site, pages, approved) -> Plan:
    sources = selected(pages, approved)
    changes = {}
    for title, pairs in inspect_links(site, sources).items():
        original = page_text(sources[title])
        choices = {k: v for k, v in pairs.items() if v}
        changed = repair_fragments(original, choices)
        if changed != original:
            changes[title] = sources[title]["revisions"][0]["revid"], changed
    return changes


def finish_plan(pages, approved) -> Plan:
    """不自行裁决是否完成；只允许删搬运脚本写出的那一行。"""
    changes = {}
    for title, page in selected(pages, approved).items():
        rev = page["revisions"][0]["revid"]
        text = page_text(page)
        matches = [
            m for m in _standalone(text, CAT_LINE_RE) if m[0].rstrip("\r\n") == MARKER
        ]
        if (
            not text.startswith("{{Init}}\n")
            or len(list(en_titles(text))) != 1
            or not any(_standalone(text, _SOURCE_LINE))
            or len(matches) != 1
            or len(_QUEUE_LINK.findall(text)) != 1
            or any(
                m.start() <= matches[0].start() < m.end()
                for m in _KEEP_RE.finditer(text)
            )
        ):
            raise ValueError(f"页首、来源或待整理标记异常：{title}")
        start, end = matches[0].span()
        changes[title] = rev, (text[:start] + text[end:]).rstrip("\n")
    return changes


def redirect_plan(categories) -> Plan:
    """分类映射先由人裁决；只补无歧义且尚不存在的另一端。"""
    mapping, _, _, _ = build_mapping(categories)
    changes = {}
    for source, target in sorted(mapping.items()):
        if source in categories or re.search(r"[|#{}<>\[\]=~]", source + target):
            continue
        body = categories[target]
        if [m[1] for m in _standalone(body, _SOURCE_LINE)] != ["Category:" + source]:
            continue
        if re.search(r"(?i)\{\{\s*category[ _]redirect\b|^\s*#", active_text(body)):
            continue
        changes["Category:" + source] = None, "{{Category redirect|" + target + "}}"
    return changes


def execute(site, changes: Plan, *, apply=False, anchors=False):
    check_zh_site(site, login=False)
    before = read_pages(site, changes)
    for title, (old, text) in changes.items():
        p = before[title]
        if (
            p["title"] != title
            or p["ns"] != (14 if old is None else 0)
            or (None if "missing" in p else p["revisions"][0]["revid"]) != old
        ):
            raise RuntimeError(f"基线变化：{title}")
        source = "" if old is None else page_text(p)
        diff = unified_diff(
            source.splitlines(), text.splitlines(), str(old), title, n=1, lineterm=""
        )
        print("\n".join(diff))
    if not apply or not changes:
        return
    check_zh_site(site)
    for title, (old, text) in changes.items():
        page = pwb.Page(site, title)
        if (
            page.site != site
            or page.title() != title
            or page.namespace() != before[title]["ns"]
        ):
            raise RuntimeError(f"目标解析异常：{title}")
        opts = (
            {"createonly": True}
            if old is None
            else {"nocreate": True, "baserevid": old}
        )
        summary = (
            "按已登记映射补分类软重定向"
            if old is None
            else "新搬运页面结构已复核，移出待整理分类"
        )
        if anchors:
            summary = "按中文章节的中英对照修正失效锚点"
        page.text = text
        page.save(summary=summary, bot=True, apply_cosmetic_changes=False, **opts)
        new = read_pages(site, [title])[title]
        rev = new["revisions"][0]
        if rev["parentid"] != (old or 0) or page_text(new) != text:
            raise RuntimeError(f"回读不符：{title}")
        print(f"{title}: {old} → {rev['revid']}", flush=True)


def inventory(site):
    pages = read_pages(
        site, (reports.ROOT + slug for slug in reports.PAGES | reports.PARTS)
    )
    for title, page in pages.items():
        text = re.sub(
            r"<noinclude>.*?</noinclude>", "", page_text(page), flags=re.DOTALL
        )
        items = [line for line in text.splitlines() if line.startswith("* ")]
        print(title, page["revisions"][0]["revid"], len(items))
        for item in items:
            print(item)
    pending = queue_pages(site)
    print(QUEUE, len(pending))
    for title, page in pending.items():
        print(page["revisions"][0]["revid"], title, list(en_titles(page_text(page))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--interwiki", action="store_true", help="追溯多候选来源，只读")
    scope.add_argument(
        "--links", nargs="*", metavar="TITLE", help="核对渲染链接，省略标题查待整理分类"
    )
    scope.add_argument(
        "--anchors", nargs="+", type=int, metavar="REVID", help="按 R 对照修正失效锚点"
    )
    scope.add_argument(
        "--finish",
        nargs="+",
        type=int,
        metavar="REVID",
        help="摘除指定修订的待整理标记",
    )
    scope.add_argument(
        "--redirect",
        nargs="+",
        metavar="NAME",
        help="按英文分类名补建软重定向（不带 Category:）",
    )
    parser.add_argument("--apply", action="store_true", help="写入刚才预览过的同一范围")
    args = parser.parse_args()
    if args.apply and not (args.finish or args.redirect or args.anchors):
        parser.error("写入必须指定已审范围")
    site = pwb.Site("zh", "re0")
    if args.interwiki:
        inspect_interwiki(site)
        return
    if args.links is not None:
        sources = read_pages(site, args.links) if args.links else queue_pages(site)
        inspect_links(site, sources)
        return
    with wiki_write_lock() if args.apply else nullcontext():
        if args.anchors:
            plan = anchor_plan(site, queue_pages(site), args.anchors)
        elif args.finish:
            plan = finish_plan(queue_pages(site), args.finish)
        elif args.redirect:
            cats = {
                t.removeprefix("Category:"): page_text(p)
                for t, p in read_namespace(site, 14).items()
            }
            options = redirect_plan(cats)
            plan = {}
            for source in args.redirect:
                title = "Category:" + source
                if title not in options:
                    parser.error(f"不存在可安全补建的映射：{title}")
                plan[title] = options[title]
        else:
            inventory(site)
            return
        execute(site, plan, apply=args.apply, anchors=bool(args.anchors))


if __name__ == "__main__":
    main()
