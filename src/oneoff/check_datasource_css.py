"""只读：检查 MediaWiki 命名空间中 CSS/JS 的 data-source 选择器。"""

import argparse
import sys
from pathlib import Path

import pywikibot


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from src.wiki_read import page_text, read_namespace

    site = pywikibot.Site("zh", "re0")
    pages = read_namespace(site, 8)
    for title, page in pages.items():
        if title.endswith((".js", ".css")) and "data-source" in page_text(page):
            print(f"FOUND data-source in {title}")
    print(f"已核对 {len(pages)} 个 MediaWiki 页面，不含外站资源。")


if __name__ == "__main__":
    main()
