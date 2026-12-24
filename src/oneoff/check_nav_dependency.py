"""一次性：验证 MediaWiki:Wiki-navigation 解析缓存对 Project:Wiki-navigation 的依赖登记。"""

import argparse

import pywikibot


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    site = pywikibot.Site("zh", "re0")
    page = pywikibot.Page(site, "MediaWiki:Wiki-navigation")
    if not page.exists():
        raise SystemExit("导航页不存在")
    print("登记依赖:", sorted(t.title() for t in page.templates(namespaces=None)))


if __name__ == "__main__":
    main()
