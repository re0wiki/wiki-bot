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


def main(out_dir: str | Path | None = None, *, site=None) -> dict[str, list[str]]:
    from src.atomic_json import write_json
    from src.wiki_read import page_text, read_namespace
    from src.wiki_text import active_text

    target_dir = Path(OUT_DIR if out_dir is None else out_dir)
    if site is None:
        site = pywikibot.Site("zh", "re0")

    # 先完整抓取所有待扫命名空间；任一失败抛错，不覆盖既有报告
    raw_ns: dict[int, dict[str, dict]] = {}
    for ns in SCAN_NAMESPACES:
        raw_ns[ns] = read_namespace(site, ns)
        print(f"ns {ns} done, pages={len(raw_ns[ns])}", flush=True)

    tpl_raw = raw_ns[TEMPLATE_NS]
    tpl_texts: dict[str, str] = {}
    templates: dict[str, str] = {}  # 短名 -> 完整标题
    for key, page in tpl_raw.items():
        full = str(page.get("title") or key)
        text = page_text(page)
        tpl_texts[full] = text
        if _is_doc_title(full):
            continue
        short = full.split(":", 1)[1] if ":" in full else full
        templates[short] = full
    print(f"候选模板（含功能子页、含重定向，不含 /doc） {len(templates)} 个")

    # 非遮罩原文用于识别重定向说明；匹配统一在 active_text 上进行
    pages_active: dict[str, str] = {}
    for pages in raw_ns.values():
        for key, page in pages.items():
            full = str(page.get("title") or key)
            pages_active[full] = active_text(page_text(page))

    result: dict[str, list[str]] = {}
    doc_only: dict[str, list[str]] = {}
    self_keys = {short: _title_key(full) for short, full in templates.items()}
    self_doc_keys = {
        short: _title_key(full + "/doc") for short, full in templates.items()
    }

    for short in sorted(templates):
        pat = usage_pattern(short)
        users: list[str] = []
        doc_users: list[str] = []
        sk, sdk = self_keys[short], self_doc_keys[short]
        for page_title, text in pages_active.items():
            pk = _title_key(page_title)
            if pk == sk or pk == sdk:
                continue  # 排除模板自身页与自身 /doc
            if pat.search(text):
                if _is_doc_title(page_title):
                    doc_users.append(page_title)
                else:
                    users.append(page_title)
        result[short] = sorted(users)
        if not users and doc_users:
            doc_only[short] = sorted(doc_users)

    zero = {t: u for t, u in result.items() if not u}
    print(f"\n=== 非 /doc 零引用模板 {len(zero)} 个 ===")
    for t in sorted(zero):
        note = ""
        m = _REDIRECT_RE.match(tpl_texts.get(templates[t], ""))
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

    target_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.datetime.now(tz=datetime.UTC).date()
    out = target_dir / f"template_usage_recheck_{today:%Y-%m-%d}.json"
    doc_out = target_dir / f"template_usage_doc_only_{today:%Y-%m-%d}.json"
    write_json(out, {t: result[t] for t in sorted(result)}, indent=1)
    write_json(doc_out, {t: doc_only[t] for t in sorted(doc_only)}, indent=1)
    print(f"\nsaved {out}")
    print(f"saved {doc_out}")
    return result


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    main()
