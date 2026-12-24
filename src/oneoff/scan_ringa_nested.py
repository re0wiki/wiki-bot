"""只读：扫描全部 Ringa 引用页，找出嵌套在 <ref> 内使用 {{Ringa}} 的页面。"""

import argparse
import re
import sys
from pathlib import Path

import pywikibot

# 排除自闭合 <ref ... />，防止跨正文匹配到下一个 </ref>
_REF = r"<ref\b(?:[^>\"']|\"[^\"]*\"|'[^']*')*?(?<!/)>(.*?)</ref\s*>"
_RINGA = r"(?<!\{)\{\{\s*(?:(?:Template|模板)\s*:\s*)?Ringa\s*(?=[|}])"


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from src.wiki_text import active_text

    site = pywikibot.Site("zh", "re0")

    tpl = pywikibot.Page(site, "Template:Ringa")

    ref = re.compile(_REF, re.IGNORECASE | re.DOTALL)
    ringa = re.compile(_RINGA, re.IGNORECASE)
    nested, normal = [], []
    for p in tpl.embeddedin(namespaces=0):
        text = active_text(p.text)
        if not ringa.search(text):
            continue
        in_ref = any(ringa.search(m[1]) for m in ref.finditer(text))
        (nested if in_ref else normal).append(p.title())

    print(f"嵌套在 <ref> 内（脚注失效 + 引用错误）: {len(nested)} 页")
    for t in nested:
        print("  -", t)
    print(f"\n未检出嵌套: {len(normal)} 页")


if __name__ == "__main__":
    main()
