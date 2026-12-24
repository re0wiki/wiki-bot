"""只读：区分主空间现役前缀与重定向，核对 Module:Title 和 Tab/Content 源码。"""

import argparse
import re
import sys
from collections import defaultdict
from pathlib import Path

import pywikibot
from pywikibot.fixes import PSEUDO_PREFIXES  # ty: ignore[unresolved-import]

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.wiki_text import active_text


def prefixes(text):
    match = re.search(r"local\s+prefixes\s*=\s*\{([^}]*)\}", text)
    if not match or not (items := re.findall(r"'([^']+)'", match[1])):
        raise ValueError("无法核对 Module:Title.prefixes")
    return set(items)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    site = pywikibot.Site("zh", "re0")
    expected = set(PSEUDO_PREFIXES)
    for redirects in (False, True):
        groups = defaultdict(list)
        for page in site.allpages(namespace=0, filterredir=redirects):
            title = page.title()
            if ":" in title:
                groups[title.partition(":")[0]].append(title)
        print("重定向（不计入现役前缀）" if redirects else "正文")
        for prefix, titles in sorted(groups.items()):
            print(f"{prefix} ({len(titles)})")
            if not redirects and prefix not in expected:
                for title in sorted(titles):
                    print(f"    {title}")
    actual = prefixes(pywikibot.Page(site, "Module:Title").text)
    tab = active_text(pywikibot.Page(site, "Template:Tab/Content").text)
    categories = re.findall(
        r"\[\[:(?:分类|分類|Category):([^|\]]+)", tab, re.IGNORECASE
    )
    missing = {p for p in expected if not any(c.startswith(p) for c in categories)}
    print(
        f"Module:Title 缺少 {sorted(expected - actual)}，额外 {sorted(actual - expected)}"
    )
    print(f"Tab/Content 未发现对应分类链接（非完整矩阵校验）: {sorted(missing)}")
    if actual != expected or missing:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
