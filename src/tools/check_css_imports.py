"""核查 Common.css 明确引入的本站 MediaWiki CSS，不扫描 JS 或外站资源。"""

import argparse
import re
from urllib.parse import parse_qs, unquote, urlsplit

import pywikibot

IMPORT = re.compile(r"@import\s+(?:url\(\s*)?[\"']?([^\s'\";)]+)", re.IGNORECASE)


def local_imports(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    for raw in IMPORT.findall(text):
        url = urlsplit(raw)
        if url.netloc and url.hostname != "rezero.fandom.com":
            continue
        if url.scheme.lower() == "mediawiki":
            target = "MediaWiki:" + unquote(url.path)
        elif url.scheme and url.scheme not in {"http", "https"}:
            continue
        elif url.path.startswith("/zh/wiki/"):
            target = unquote(url.path.removeprefix("/zh/wiki/"))
        elif url.path.startswith("/zh/") or not url.path or url.path == "index.php":
            target = parse_qs(url.query).get("title", [""])[0]
        else:
            continue
        if target.lower().startswith("mediawiki:") and target.lower().endswith(".css"):
            yield target.replace("_", " ")


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    site = pywikibot.Site("zh", "re0")
    common = pywikibot.Page(site, "MediaWiki:Common.css")
    if not common.exists():
        raise SystemExit("MediaWiki:Common.css 不存在")
    failed = []
    for title in sorted(set(local_imports(common.text))):
        page = pywikibot.Page(site, title)
        status = (
            "MISSING"
            if not page.exists()
            else "EMPTY"
            if not page.text.strip()
            else "OK"
        )
        print(f"{title}: {status}")
        if status != "OK":
            failed.append(title)
    if failed:
        raise SystemExit(f"{len(failed)} 项导入缺失或为空")


if __name__ == "__main__":
    main()
