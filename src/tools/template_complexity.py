"""分析 zh 站模板源码的复杂度，找出适合用 Lua Module 重写的候选。

只读。输出到 logs/template_complexity.json 并打印排序后的候选清单。
范围：Template 命名空间的非重定向、非 /doc 页面（含功能子页模板，排除重定向与文档页）。
正文经共享 read_namespace 完整读取（失败抛错，不覆盖旧报告）；指标在 active_text 掩蔽后
去掉 <noinclude> 的可转置源码上统计，参数三花括号 {{{}}} 不计为模板调用或模板嵌套。
长度按这段源码中的非空白字符计，避免把注释等长遮罩计入分数。source_len 是计分前的原长。
复杂度指标：
- parser function 数量（#if/#ifeq/#switch/#expr/#ifexist/#time/#invoke 等）
- 嵌套深度（{{ }} 括号深度最大值）
- 可转置源码长度
- 是否已走 Module（含 #invoke）
"""

import re
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    _root = str(Path(__file__).resolve().parents[2])
    if _root not in sys.path:
        sys.path.insert(0, _root)

import pywikibot

OUT_JSON = "logs/template_complexity.json"
TEMPLATE_NS = 10

NOINCLUDE_RE = re.compile(r"<noinclude>(.*?)</noinclude>", re.DOTALL | re.IGNORECASE)
REDIRECT_RE = re.compile(r"\s*#\s*(?:redirect|重定向)", re.IGNORECASE)
PARSER_RE = re.compile(r"(?<!\{)\{\{(?!\{)\s*(#\w+)\s*[:|}]")
INVOKE_RE = re.compile(r"(?<!\{)\{\{(?!\{)\s*#invoke\s*:", re.IGNORECASE)
TEMPLATE_CALL_RE = re.compile(r"(?<!\{)\{\{(?!\{)(?![#!])")


def max_depth(text: str) -> int:
    """{{ }} 最大嵌套深度；{{{ }}} 参数括号与模板括号按栈分别配对，不计入模板深度。"""
    stack: list[str] = []
    depth = best = 0
    i, n = 0, len(text)
    while i < n:
        if text.startswith("{{{", i):
            stack.append("param")
            i += 3
        elif text.startswith("{{", i):
            stack.append("tpl")
            depth += 1
            best = max(best, depth)
            i += 2
        elif text.startswith("}}}", i) and stack and stack[-1] == "param":
            stack.pop()
            i += 3
        elif text.startswith("}}", i):
            if stack and stack.pop() == "tpl":
                depth -= 1
            i += 2
        else:
            i += 1
    return best


def main(out_path: str | Path | None = None, *, site=None) -> list[dict[str, Any]]:
    from src.atomic_json import write_json
    from src.wiki_read import page_text, read_namespace
    from src.wiki_text import active_text

    if site is None:
        site = pywikibot.Site("zh", "re0")
    out_path = Path(OUT_JSON if out_path is None else out_path)

    raw_pages = read_namespace(site, TEMPLATE_NS)
    rows: list[dict[str, Any]] = []
    for key, page in sorted(raw_pages.items()):
        full = str(page.get("title") or key)
        short = full.split(":", 1)[1] if ":" in full else full
        last_seg = short.rsplit("/", 1)[-1].strip().casefold()
        if "/" in short and last_seg == "doc":
            continue
        text = page_text(page)
        active = active_text(text)
        if REDIRECT_RE.match(active):
            continue
        body = NOINCLUDE_RE.sub("", active)
        funcs = PARSER_RE.findall(body)
        rows.append(
            {
                "title": full,
                "len": len("".join(body.split())),
                "source_len": len(text),
                "parser_funcs": len(funcs),
                "func_kinds": sorted({f.lower() for f in funcs}),
                "max_depth": max_depth(body),
                "uses_module": bool(INVOKE_RE.search(body)),
                "n_templates_called": len(TEMPLATE_CALL_RE.findall(body)),
            }
        )

    # 复杂度分：parser function 数量*3 + 嵌套深度*2 + 长度/200
    for r in rows:
        r["score"] = r["parser_funcs"] * 3 + r["max_depth"] * 2 + r["len"] / 200

    rows.sort(key=lambda r: (-r["score"], r["title"]))

    write_json(out_path, rows, indent=1)

    print(f"{'模板':<28} {'长度':>6} {'函数':>4} {'深度':>4} {'Module':>6}  函数种类")
    for r in rows[:30]:
        print(
            f"{r['title'][:27]:<28} {r['len']:>6} {r['parser_funcs']:>4} "
            f"{r['max_depth']:>4} {r['uses_module']!s:>6}  {','.join(r['func_kinds'])}"
        )
    print(
        "\n零 parser function 且嵌套深度不超过 2 的简单模板数:",
        sum(1 for r in rows if r["parser_funcs"] == 0 and r["max_depth"] <= 2),
    )
    return rows


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    main()
