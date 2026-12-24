"""审计全站指向维基百科非中文站的链接。

扫描 zh 站主空间全部页面源码（共享 read_namespace 完整取数，active_text 掩蔽注释
与 nowiki/pre 等标签），找出 ``[[wikipedia:...]]`` 链接，按规范键分组：
语言码小写（裸写或首段为标题命名空间时默认 en），目标经 normalize（首字母大写、下划线与
空白归一）并去 #锚点。语言前缀取自 pywikibot wikipedia_family 的离线已知语种及常见变体，
不用短码正则猜测；首段既非已知语种也非标题命名空间时，保留含原前缀的目标并单列到
``UNKNOWN_LANG``（``"_unknown"``）键下；空目标（含 ``en:`` 后为空）不计入。
scan() 返回 (语言 -> 规范目标 -> 页面集, 完整抓取页数)，保持既有消费者接口。只读，不写 wiki。

用法：uv run python src/tools/audit_wikipedia_links.py
"""

import re
import sys
from collections import defaultdict
from pathlib import Path

if __package__ in (None, ""):
    _root = str(Path(__file__).resolve().parents[2])
    if _root not in sys.path:
        sys.path.insert(0, _root)

import pywikibot
from pywikibot.families.wikipedia_family import Family as WikipediaFamily

# [[wikipedia:en:X|Y]] / [[wikipedia:X]]（裸写 = en）/ [[wikipedia:zh:X]]（前缀大小写不敏感）
LINK_RE = re.compile(
    r"\[\[\s*wikipedia\s*:\s*(?P<body>[^\]|]*)(?:\|[^\]]*)?\]\]", re.IGNORECASE
)
KNOWN_LANGS = (
    frozenset(WikipediaFamily.codes)
    | frozenset(WikipediaFamily.closed_wikis)
    | frozenset(WikipediaFamily.code_aliases)
    | frozenset(
        {
            "zh-hans",
            "zh-hant",
            "zh-cn",
            "zh-tw",
            "zh-hk",
            "zh-mo",
            "zh-sg",
            "sr-ec",
            "sr-el",
        }
    )
)
# 标题中常见命名空间（含 talk 与别名）：首段命中时整个 body 是 en 站标题而非语种前缀。
TITLE_NAMESPACES = frozenset(
    {
        "media",
        "special",
        "talk",
        "user",
        "user talk",
        "project",
        "project talk",
        "wikipedia",
        "wikipedia talk",
        "file",
        "image",
        "file talk",
        "image talk",
        "mediawiki",
        "mediawiki talk",
        "template",
        "template talk",
        "help",
        "help talk",
        "category",
        "category talk",
        "portal",
        "portal talk",
        "draft",
        "draft talk",
        "module",
        "module talk",
        "book",
        "book talk",
        "timedtext",
        "timedtext talk",
        "gadget",
        "gadget talk",
    }
)
UNKNOWN_LANG = "_unknown"


def scan(site=None) -> tuple[dict[str, dict[str, set[str]]], int]:
    """全量扫描主空间源码，返回 (语言 -> 规范目标 -> 页面集, 完整抓取页数)。

    read_namespace 内置完整性对账（缺页/缺正文/分页异常直接抛 ValueError），不静默跳过缺页。
    """
    from src.wiki_read import page_text, read_namespace
    from src.wiki_text import active_text, normalize

    if site is None:
        site = pywikibot.Site("zh", "re0")
    pages = read_namespace(site, 0)
    raw_hits: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    total = 0
    for key, p in pages.items():
        page_title = str(p.get("title") or key)
        text = active_text(page_text(p))
        total += 1
        for m in LINK_RE.finditer(text):
            body = m.group("body").strip()
            lang, sep, rest = body.partition(":")
            prefix_norm = lang.strip().lower().replace("_", "-")
            ns_norm = " ".join(lang.strip().lower().replace("_", " ").split())
            if sep and prefix_norm in KNOWN_LANGS:
                lang_norm = prefix_norm
                target_raw = rest.strip()
            elif sep and ns_norm not in TITLE_NAMESPACES:
                lang_norm, target_raw = UNKNOWN_LANG, body
            else:
                lang_norm, target_raw = "en", body  # 裸写默认 en.wikipedia
            target_raw = target_raw.split("#", 1)[0].strip()
            if not target_raw or target_raw.endswith(":"):
                continue
            target = normalize(target_raw)
            if target:
                raw_hits[lang_norm][target].add(page_title)
    hits = {lang: dict(targets) for lang, targets in raw_hits.items()}
    return hits, total


def main() -> None:
    site = pywikibot.Site("zh", "re0")
    hits, total = scan(site=site)
    print(f"pages fetched: {total}")
    # 附加粗下限兜底（硬完整性已由 read_namespace 保证）
    stats = site.simple_request(
        action="query",
        meta="siteinfo",
        siprop="statistics",
        format="json",
        formatversion="2",
    ).submit()
    articles = stats["query"]["statistics"]["articles"]
    if total < articles:
        raise RuntimeError(f"只抓到 {total} 页，少于 articles={articles}，分页被截断")

    for lang in sorted(hits):
        label = (
            "未判定语言前缀（保留原目标）"
            if lang == UNKNOWN_LANG
            else f"wikipedia:{lang}"
        )
        print(f"== {label} == ({len(hits[lang])} 个目标)")
        for target in sorted(hits[lang]):
            pages = sorted(hits[lang][target])
            print(f"  {target}  <- {', '.join(pages)}")


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    main()
