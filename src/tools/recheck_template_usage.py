"""只读：指定命名空间的模板用量复核（批量 wikitext grep）。

口径：
- 候选保留顶层模板与功能子页模板（含重定向名），排除 /doc 文档子页本身。
- 正文经共享 read_namespace 完整读取（缺页/缺正文即抛错，不写报告），先经
  active_text 掩蔽注释与 nowiki/pre/source/syntaxhighlight。
- 正则忽略大小写，允许 subst:/safesubst: 与可选 Template: 前缀，排除三花括号参数 {{{...}}}。
- 排除模板自身页与自身 /doc；功能子页仍作为调用方保留。
- 非 /doc 引用写入 logs/template_usage_recheck_<日期>.json（保持 {模板短名: [引用页]} 结构）；
  仅在其他文档页（/doc）命中的模板另分入 logs/template_usage_doc_only_<日期>.json 并在终端单列。
"""

import datetime
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    _root = str(Path(__file__).resolve().parents[2])
    if _root not in sys.path:
        sys.path.insert(0, _root)

import pywikibot

TEMPLATE_NS = 10
SCAN_NAMESPACES = (0, 2, 4, 6, 8, 10, 14, 828)
OUT_DIR = "logs"

_REDIRECT_RE = re.compile(r"\s*#\s*(?:redirect|重定向)\s*\[\[([^\]|]+)", re.IGNORECASE)


def _is_doc_title(title: str) -> bool:
    return "/" in title and title.rsplit("/", 1)[1].strip().casefold() == "doc"


def _title_key(title: str) -> str:
    from src.wiki_text import normalize

    n = normalize(title)
    if ":" in n:
        ns, name = n.split(":", 1)
        if ns.casefold() in ("template", "模板"):
            ns = "Template"
        n = f"{ns}:{name[:1].upper()}{name[1:]}"
    return n


def usage_pattern(name: str) -> re.Pattern[str]:
    """匹配模板调用（含 {{Template:X}}、subst/safesubst），避开 {{{参数}}} 与左侧花括号粘连。"""
    parts = [re.escape(p) for p in re.split(r"[ _]+", name.strip()) if p]
    name_re = r"[ _]+".join(parts) if parts else re.escape(name)
    return re.compile(
        r"(?<!\{)\{\{(?!\{)\s*"
        r"(?:(?:subst|safesubst)\s*:\s*)?"
        r"(?:(?:Template|模板)\s*:\s*)?" + name_re + r"\s*(?=\||\}\})",
        re.IGNORECASE,
    )


def _load_sources(site):
    """一次读取每个命名空间：保留模板原文用于识别重定向，调用只看有效源码。"""
    from src.wiki_read import page_text, read_namespace
    from src.wiki_text import active_text

    templates = {}
    sources = {}
    for ns in SCAN_NAMESPACES:
        pages = read_namespace(site, ns)
        print(f"ns {ns} done, pages={len(pages)}", flush=True)
        for key, page in pages.items():
            title = str(page.get("title") or key)
            text = page_text(page)
            sources[title] = (_title_key(title), active_text(text))
            if ns == TEMPLATE_NS and not _is_doc_title(title):
                short = title.split(":", 1)[-1]
                templates[short] = (title, text)
    return templates, sources


def _collect_usage(templates, sources):
    """功能子页不是文档，命中时必须计入实际调用者。"""
    result: dict[str, list[str]] = {}
    doc_only: dict[str, list[str]] = {}
    for short in sorted(templates):
        pat = usage_pattern(short)
        users: list[str] = []
        doc_users: list[str] = []
        full, _ = templates[short]
        excluded = {_title_key(full), _title_key(full + "/doc")}
        for title, (key, text) in sources.items():
            if key in excluded or not pat.search(text):
                continue
            target = doc_users if _is_doc_title(title) else users
            target.append(title)
        result[short] = sorted(users)
        if not users and doc_users:
            doc_only[short] = sorted(doc_users)
    return result, doc_only


def _print_summary(templates, result, doc_only):
    zero = {t: u for t, u in result.items() if not u}
    print(f"\n=== 非 /doc 零引用模板 {len(zero)} 个 ===")
    for t in sorted(zero):
        note = ""
        m = _REDIRECT_RE.match(templates[t][1])
        if m:
            note = f" [重定向 -> {m.group(1).strip()}]"
        if t in doc_only:
            note += " [仅 /doc 命中，见下方分列]"
        print(f"  {t}{note}")

    print(f"\n=== 仅在文档页（/doc）被引用 {len(doc_only)} 个（不计入非 doc 引用）===")
    for t in sorted(doc_only):
        print(f"  {t}: {doc_only[t]}")

    low = {t: u for t, u in result.items() if 0 < len(u) <= 2}
    print(f"\n=== 非 doc 引用 1-2 处的模板 {len(low)} 个 ===")
    for t in sorted(low):
        print(f"  {t}: {low[t]}")


def main(out_dir: str | Path | None = None, *, site=None) -> dict[str, list[str]]:
    from src.atomic_json import write_json

    target_dir = Path(OUT_DIR if out_dir is None else out_dir)
    if site is None:
        site = pywikibot.Site("zh", "re0")
    templates, sources = _load_sources(site)
    print(f"候选模板（含功能子页、含重定向，不含 /doc） {len(templates)} 个")
    result, doc_only = _collect_usage(templates, sources)
    _print_summary(templates, result, doc_only)

    target_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.datetime.now(tz=datetime.UTC).date()
    out = target_dir / f"template_usage_recheck_{today:%Y-%m-%d}.json"
    doc_out = target_dir / f"template_usage_doc_only_{today:%Y-%m-%d}.json"
    write_json(out, result, indent=1)
    write_json(doc_out, doc_only, indent=1)
    print(f"\nsaved {out}")
    print(f"saved {doc_out}")
    return result


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    main()
