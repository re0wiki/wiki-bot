"""双向审计主空间：同名搬运链对照源码的有效 en 声明，不读 langlinks 派生表。

前向以 en 正文页为单位，反向以 zh 声明为单位；多个桶可能涉及同一页，不能相加作页面数。
"""

import argparse
import re
import sys
from collections import defaultdict
from pathlib import Path

import pywikibot

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.atomic_json import write_json
from src.wiki_read import page_text, read_namespace, resolve_title
from src.wiki_text import active_text, en_titles, normalize

OUT = Path("logs/langlink_audit_v3.json")
REDIRECT = re.compile(
    r"^\s*#(?:redirect|重定向|重新導向)\s*:?\s*\[\[\s*:?([^#|\]]+)", re.IGNORECASE
)


def _redirects(sources):
    return {
        title: normalize(m[1])
        for title, text in sources.items()
        if (m := REDIRECT.match(active_text(text)))
    }


def _target(title, redirects, sources):
    try:
        final = resolve_title(title, {}, redirects)
    except ValueError:
        return None
    return final if final in sources else None


def _collect_claims(zh, zh_red, report):
    links = {}
    claims = defaultdict(list)
    for z, text in sorted(zh.items()):
        targets = list(dict.fromkeys(map(normalize, en_titles(text))))
        if not targets:
            continue
        if z in zh_red:
            report["redirect_with_link"].append((z, targets[0]))
            continue
        if len(targets) > 1:
            report["multiple_links"].append((z, targets))
        links[z] = targets[0]
        for e in targets:
            claims[e].append(z)
    report["duplicate_claim"] = [
        (e, pages) for e, pages in sorted(claims.items()) if len(pages) > 1
    ]
    return links


def _check_transfers(source_titles, zh, zh_red, links, report):
    """同名搬运链：从英文正文页找中文目标，并核对其反向声明。"""
    names = {}
    for e in sorted(source_titles):
        z = _target(e, zh_red, zh)
        if z is None:
            if e in zh_red:
                report["unresolved_redirect"].append(("zh", e))
            else:
                report["untransferred"].append(e)
            continue
        names[e] = z
        if z not in links:
            report["missing_link"].append((e, z))
        elif links[z] == e:
            report["match"].append((e, z))
        else:
            report["divergent"].append((e, z, links[z]))
    return names


def _check_claims(links, names, en, en_red, zh, report):
    """从中文声明反查英文页，区分红链、改名和已有异名对应页。"""
    for z, e in links.items():
        if e in en_red:
            target = _target(e, en_red, en)
            if target is None:
                report["unresolved_redirect"].append(("en", z, e))
            else:
                report["link_via_en_redirect"].append((z, e, target))
        elif e not in en:
            report["dead_link"].append((z, e))
        elif e not in zh:
            report["link_no_counterpart"].append((z, e, None))
        elif e in names and names[e] != z:
            report["cross_link"].append((z, e, names[e]))


def compare(en, zh):
    en_red, zh_red = _redirects(en), _redirects(zh)
    report = {
        k: []
        for k in (
            "match",
            "missing_link",
            "divergent",
            "untransferred",
            "dead_link",
            "link_via_en_redirect",
            "link_no_counterpart",
            "redirect_with_link",
            "cross_link",
            "duplicate_claim",
            "multiple_links",
            "unresolved_redirect",
        )
    }
    links = _collect_claims(zh, zh_red, report)
    names = _check_transfers(en.keys() - en_red.keys(), zh, zh_red, links, report)
    _check_claims(links, names, en, en_red, zh, report)
    return report


def _sources(code):
    site = pywikibot.Site(code, "re0")
    pages = read_namespace(site, 0, batch_size=25)
    if not pages:
        raise ValueError(f"{code} 主空间枚举为空，停止审计")
    return {title: page_text(page) for title, page in pages.items()}


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    en, zh = _sources("en"), _sources("zh")
    report = compare(en, zh)
    print(f"en {len(en)} 页，zh {len(zh)} 页。以下按方向分桶，可能重叠：")
    for name, rows in report.items():
        print(f"{name}: {len(rows)}")
        if name != "match":
            for row in rows[:60]:
                print("  ", row)
    write_json(OUT, report, indent=1)
    print(f"完整结果：{OUT}")


if __name__ == "__main__":
    main()
