"""实际显示红链审计：渲染 HTML 提取，绕过 Special:WantedPages 的探测污染。只读，匿名可达。

背景：Module:Init 的 tab() 对每个注册后缀做 mw.title.exists 探测、Tab 模板做
prev/next 探测、Init 的 category() 输出矩阵分类——存在性探测与 #ifexist 同源，
登记进 pagelinks/categorylinks，WantedPages 由此被「不显示」的探测目标填满
（实测 top-1000 中 946 探测子页 + 46 矩阵分类）。登记是缓存失效的设计需求，
Scribunto 无免登记探测 API，源头改不掉；且 querypage API 封顶 1000。

「实际显示的红链」的唯一权威是渲染后 HTML。Fandom 红链标记（SEO 防爬定制）：
<span class="new" title="目标（页面不存在）" data-uncrawlable-url="base64…">文本</span>
——不是 <a>、没有 href；旧 parser cache 路径下亦可能出现 <a class="new"> 与
<a class="newcategory">（页脚红分类），故 class 与标签名两种形态都覆盖。

做法：内容命名空间（0/4/10/14）非重定向页逐页 action=parse&prop=text|categorieshtml，
按红链目标聚合显示位置，正文红链与页脚分类红链分开统计。输出
logs/redlinks_audit.json + logs/redlinks_audit.md。
全量约 2800 次 parse 请求，~25 分钟；解析或单页网络传输失败的页非零退出并重跑即可。
部分页面解析失败时，不覆盖既有完整报告 OUT_JSON/OUT_MD，改写同目录
*.partial.json / *.partial.md 并退出码 1。

注意：分类页（ns14）的 {{Tab/Content}} 折叠导航表裸链全量前缀×后缀矩阵分类，
未建页的会作为正文红链出现——设计内行为，是否处理人工裁决。
"""

import os
import sys
import tempfile
from collections import defaultdict
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path

if __package__ in (None, ""):
    _root = str(Path(__file__).resolve().parents[2])
    if _root not in sys.path:
        sys.path.insert(0, _root)

import requests
from tqdm import tqdm

import pywikibot

RED_SUFFIX = "（页面不存在）"

OUT_JSON = "logs/redlinks_audit.json"
OUT_MD = "logs/redlinks_audit.md"


class _RedLinkParser(HTMLParser):
    """只收 <a>/<span> 中 class 词项精确含 new/newcategory、且自身带 title 属性的元素。"""

    def __init__(self) -> None:
        super().__init__()
        self.targets: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in ("a", "span"):
            return
        cls = None
        title = None
        for key, value in attrs:
            if key == "class" and cls is None:
                cls = value
            elif key == "title" and title is None:
                title = value
        if cls is None or title is None:
            return
        classes = cls.split()
        if "new" not in classes and "newcategory" not in classes:
            return
        target = title.removesuffix(RED_SUFFIX)
        if target:
            self.targets.add(target)


def red_targets(html: str) -> set[str]:
    """渲染 HTML 中的红链目标集（自身 title 属性，剥「（页面不存在）」后缀）。"""
    parser = _RedLinkParser()
    parser.feed(html or "")
    parser.close()
    return parser.targets


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _partial_paths(json_path: Path, md_path: Path) -> tuple[Path, Path]:
    return (
        json_path.with_name(json_path.stem + ".partial.json"),
        md_path.with_name(md_path.stem + ".partial.md"),
    )


def _html_text(value) -> str:
    if isinstance(value, dict):
        value = value.get("*")
    if not isinstance(value, str):
        raise TypeError("缺失或无法解析的 HTML 字段")
    return value


NAMESPACES = (0, 4, 10, 14)  # 主 / Project / Template / Category


def ns_titles(site) -> list[str]:
    """内容命名空间非重定向页标题全集（list=allpages 分页，匿名上限 500/批）。"""
    titles = []
    for ns in NAMESPACES:
        cont = {}
        seen_cursors = set()
        while True:
            data = site.simple_request(
                action="query",
                list="allpages",
                apnamespace=str(ns),
                apfilterredir="nonredirects",
                aplimit="max",
                formatversion="2",
                **cont,
            ).submit()
            titles += [p["title"] for p in data["query"]["allpages"]]
            if "continue" not in data:
                break
            cont = data["continue"]
            token = tuple(sorted(cont.items()))
            if not token or token in seen_cursors:
                raise ValueError(f"ns {ns} 标题分页游标为空或重复")
            seen_cursors.add(token)
    if len(titles) != len(set(titles)):
        raise ValueError("标题枚举重复，不能确认扫描范围")
    return titles


def fmt_pages(pages: set[str]) -> str:
    ordered = sorted(pages)
    shown = "、".join(f"`{p}`" for p in ordered[:10])
    return shown + (f" 等 {len(ordered)} 页" if len(ordered) > 10 else "")


def main():
    from src.atomic_json import write_json

    site = pywikibot.Site("zh", "re0")
    titles = ns_titles(site)
    print(
        f"内容命名空间 {NAMESPACES} 非重定向页 {len(titles)}，逐页解析渲染 HTML",
        flush=True,
    )

    body: dict[str, set[str]] = defaultdict(set)  # 正文红链目标 -> 显示它的页面
    footer: dict[str, set[str]] = defaultdict(set)  # 页脚分类红链目标 -> 页面
    failed = []
    for title in tqdm(titles, desc="parse"):
        try:
            data = site.simple_request(
                action="parse",
                page=title,
                prop="text|categorieshtml",
                formatversion="2",
            ).submit()
            parsed = data["parse"]
            body_targets = red_targets(_html_text(parsed["text"]))
            footer_targets = red_targets(_html_text(parsed["categorieshtml"]))
        except (
            pywikibot.exceptions.Error,
            OSError,
            requests.exceptions.RequestException,
            KeyError,
            TypeError,
            ValueError,
            RuntimeError,
        ) as e:
            failed.append(f"{title} ({e!r})")
            continue
        for t in body_targets:
            body[t].add(title)
        for t in footer_targets:
            footer[t].add(title)

    ts = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    result = {
        "generated_at": ts,
        "pages_attempted": len(titles),
        "pages_scanned": len(titles) - len(failed),
        "pages_failed": failed,
        "body_redlinks": {t: sorted(ps) for t, ps in sorted(body.items())},
        "footer_redcats": {t: sorted(ps) for t, ps in sorted(footer.items())},
    }

    def section(items: dict[str, set[str]]) -> list[str]:
        lines = []
        for t, ps in sorted(items.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            lines.append(f"- `{t}` ← {fmt_pages(ps)}")
        return lines or ["（无）"]

    md = "\n".join(
        [
            f"# 实际显示红链审计（{ts}）",
            "",
            f"扫描命名空间 {NAMESPACES} 非重定向页 {len(titles)}，解析失败 {len(failed)}。",
            *(f"- 解析失败：`{item}`" for item in failed),
            "数据源是渲染后 HTML 的红链元素，不含 Init/Tab 存在性探测目标。",
            "",
            f"## 正文红链（{len(body)} 个目标）",
            "",
            *section(body),
            "",
            f"## 页脚分类红链（{len(footer)} 个目标）",
            "",
            *section(footer),
            "",
        ]
    )

    json_path = Path(OUT_JSON)
    md_path = Path(OUT_MD)
    partial_json, partial_md = _partial_paths(json_path, md_path)

    if failed:
        write_json(partial_json, result, indent=2)
        _write_text_atomic(partial_md, md)
        print(f"\n正文红链 {len(body)} 个目标，页脚分类红链 {len(footer)} 个目标")
        print(
            f"解析失败 {len(failed)} 页（正式报告未覆盖，部分结果另存）: {failed[:10]}"
        )
        print(f"部分报告: {partial_md}  部分数据: {partial_json}")
        raise SystemExit(1)

    write_json(json_path, result, indent=2)
    _write_text_atomic(md_path, md)
    partial_json.unlink(missing_ok=True)
    partial_md.unlink(missing_ok=True)

    print(f"\n正文红链 {len(body)} 个目标，页脚分类红链 {len(footer)} 个目标")
    print(f"报告: {OUT_MD}  数据: {OUT_JSON}")
    return result


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    main()
