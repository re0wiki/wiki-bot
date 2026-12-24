"""检查 Template:Init 的引用覆盖：主空间非重定向条目数 vs Init 引用数。

只读。输出：总数对比 + 未引用 Init 的主空间条目清单。
"""

import argparse

import pywikibot


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    site = pywikibot.Site("zh", "re0")
    init = pywikibot.Page(site, "Template:Init")
    aliases = list(init.backlinks(filter_redirects=True, follow_redirects=False))
    print("重定向链入：", [p.title() for p in aliases])
    titles = {p.title() for p in site.allpages(namespace=0, filterredir=False)}
    used = {
        page.title()
        for tpl in [init, *aliases]
        for page in tpl.embeddedin(namespaces=0)
    }
    missing = titles - used
    print(f"主空间非重定向页面: {len(titles)}，未登记 Init 引用: {len(missing)}")
    for title in sorted(missing):
        print(f"  - {title}")


if __name__ == "__main__":
    main()
