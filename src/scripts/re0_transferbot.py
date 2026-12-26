"""把 en 主空间有、zh 主空间没有的页面批量搬运到 zh（高效版 transferbot）。

1. en/zh 主空间标题集内存比对出缺失页；
2. 缺失页的 en 内容经 query_pages(redirects=1) 批量取回（en 重定向解析到
   终态），剥除分类链接后按 fork 补丁格式加页首与 [[Category:新搬运待整理]] 创建；
3. 缺失但已被 zh 正文源码 [[en:X]] 覆盖的 en 页不搬内容，改建指向该 zh 页的
   重定向（zh 链接先解析到 en 终态标题；多页争同 en 终态时跳过并记明细）；
4. 创建前对缺失清单做一次 zh 侧批量复核；所有创建均 createonly=True，遇
   PageCreatedConflictError 跳过不覆盖；-s 模拟下零写入。
"""

import re
import sys
from pathlib import Path
from typing import NamedTuple

import pywikibot as pwb
from pywikibot import config, maintenance
from pywikibot.exceptions import InvalidTitleError, PageCreatedConflictError

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.reports import add, link, literal
from src.wiki_cli import script_args, zh_site
from src.wiki_read import page_text, query_pages, read_namespace
from src.wiki_text import active_text, en_title, normalize

HEADER = "{{Init}}\n{{To do}}\n"
FOOTER_CATEGORY = "\n[[Category:新搬运待整理]]"

CAT_LINK_RE = re.compile(r"\[\[[ \t]*category[ \t]*:[^\[\]\r\n]*\]\]", re.IGNORECASE)
CAT_ONLY_LINE_RE = re.compile(
    r"^[ \t]*(?:\[\[[ \t]*category[ \t]*:[^\[\]\r\n]*\]\][ \t]*)*\r?$",
    re.IGNORECASE,
)


class Coverage(NamedTuple):
    covered: dict[str, str]  # en 终态标题（归一）→ 唯一认领它的 zh 标题
    conflicts: dict[str, list[str]]  # en 终态标题（归一）→ 争用的 zh 标题列表


def _remove_spans(text: str, spans: list[tuple[int, int]]) -> str:
    """从原文删除指定区间（合并重叠或首尾相接区间，保留其余字节不变）。"""
    if not spans:
        return text
    merged: list[list[int]] = []
    for s, e in sorted(spans):
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    out = []
    cur = 0
    for s, e in merged:
        out.append(text[cur:s])
        cur = e
    out.append(text[cur:])
    return "".join(out)


def strip_en_categories(en_text: str) -> str:
    """剥除 en 源码的活跃分类链接（en 分类在 zh 必为红链；zh 分类由 Init 自动打）。

    大小写不敏感；仅当原始整行只有分类链接与空白时连同 CRLF/LF 换行一起删，
    其余（含同行注释、nowiki、多行注释起点或正文的行）只删分类链接本身、
    保留该行其余字节与换行；注释与 nowiki 内的分类样文本不动。
    """
    masked = active_text(en_text)
    spans: list[tuple[int, int]] = []
    for m in CAT_LINK_RE.finditer(en_text):
        if masked[m.start() : m.end()] != m.group(0):
            continue  # 位于注释/nowiki 等掩蔽区内
        ls = en_text.rfind("\n", 0, m.start()) + 1
        le = en_text.find("\n", m.end())
        le = len(en_text) if le == -1 else le
        if CAT_ONLY_LINE_RE.fullmatch(en_text[ls:le]):
            end = le + 1 if le < len(en_text) else le
            spans.append((ls, end))
        else:
            spans.append((m.start(), m.end()))
    return _remove_spans(en_text, spans)


def build_text(en_text: str, title: str) -> str:
    """fork 补丁同款：页首 {{Init}}{{To do}} + 原文 + 来源链接 + 待整理分类。"""
    return f"{HEADER}{strip_en_categories(en_text)}\n[[en:{title}]]{FOOTER_CATEGORY}"


def build_summary(title: str) -> str:
    """fork 补丁同款摘要（i18n transferbot-summary 的 zh 文案）。"""
    return f"自[[en:{title}]]搬运页面"


def build_redirect_summary(title: str, target: str) -> str:
    return f"[[en:{title}]]的内容已由[[{target}]]收录，建重定向"


def collect_covered(zh, en) -> Coverage:
    """zh 正文页源码 [[en:X]] 覆盖图与多页争同 en 明细。

    重定向页携带的链接不算覆盖（属 audit_langlinks 的 redirect_with_link
    缺陷类，链接应已在最终目标页上）。en 链接经 redirects=1 解析到 en 终态
    标题；同一 en 终态被多个 zh 页认领时不猜目标，记入 conflicts 并打日志。
    """
    claims = {
        title: target
        for title, page in read_namespace(zh, 0, filterredir=False).items()
        if (target := en_title(page_text(page)))
    }
    # 遗漏任一认领可能给已有正文再搬一份，不把取数不全当作无人认领。
    resolved = query_pages(en, sorted(set(claims.values())), prop="info", redirects="1")
    coverage = resolve_claims(claims, resolved)
    for title, titles in coverage.conflicts.items():
        pwb.warning(
            f"多页争同 en 页 en:{title}，跳过该 en 页的重定向与搬运: {', '.join(titles)}"
        )
    return coverage


def resolve_claims(claims: dict[str, str], resolved: dict[str, dict]) -> Coverage:
    """按 en 最终目标分组。搬运决策和分类任务的常规报告使用同一判据。"""
    by_final: dict[str, set[str]] = {}
    for title, req in claims.items():
        p = resolved[req]
        if "missing" not in p:
            by_final.setdefault(normalize(p["title"]), set()).add(title)

    covered: dict[str, str] = {}
    conflicts: dict[str, list[str]] = {}
    for key, zh_titles in sorted(by_final.items()):
        if len(zh_titles) > 1:
            conflicts[key] = sorted(zh_titles)
        else:
            covered[key] = next(iter(zh_titles))
    return Coverage(covered, conflicts)


def recheck_missing(zh, titles: list[str]) -> list[str]:
    """竞争防护：创建前 zh 侧批量复核存在性（通常 1 次请求）。"""
    if not titles:
        return []
    resolved = query_pages(zh, titles, prop="info")
    return [t for t in titles if t in resolved and "missing" in resolved[t]]


def save_new_page(page, summary: str) -> bool:
    """只允许创建新页；竞争产生的页面保留给人工/后续任务。"""
    try:
        page.save(summary=summary, bot=True, createonly=True)
        return True
    except PageCreatedConflictError:
        pwb.warning(f"页面已被其他编辑创建，跳过: {page.title()}")
        return False


def _resolve_zh_target(zh, title: str):
    """按 zh 解析后的站点与命名空间判定；角色: 等伪前缀仍是主空间。"""
    try:
        page = pwb.Page(zh, title)
        page_site = page.site
        ns = page.namespace()
    except InvalidTitleError as exc:
        add(f"{link(title, 'en')}：中文站目标标题无效（{literal(title)}）")
        pwb.warning(f"zh 建页目标无效 {title}，跳过: {exc}")
        return None
    if page_site != zh:
        add(f"{link(title, 'en')}：目标在中文站解析为跨站链接")
        pwb.warning(f"建页目标 {title} 解析到非 zh 站点，跳过")
        return None
    if ns != 0:
        add(f"{link(title, 'en')}：{link(title)} 不在中文站主空间")
        pwb.warning(f"建页目标 {title} 解析到非主空间（ns={int(ns)}），跳过")
        return None
    return page


def _create_redirects(zh, titles: list[str], covered: dict[str, str]) -> None:
    for title in titles:
        target = covered[title]
        page = _resolve_zh_target(zh, title)
        if page is None:
            continue
        if config.simulate:
            pwb.info(f"将建重定向 {title} -> {target}")
            continue
        page.text = f"#REDIRECT [[{target}]]"
        if save_new_page(page, build_redirect_summary(title, target)):
            pwb.info(f"已建重定向 {title} -> {target}")


def _copy_pages(en, zh, titles: list[str], zh_titles: set[str], cov: Coverage) -> None:
    # en 重定向经 redirects=1 解析到终态，按终态标题建页并去重
    done_en: set[str] = set()
    for i in range(0, len(titles), 50):
        batch = titles[i : i + 50]
        pages = query_pages(
            en,
            batch,
            prop="revisions",
            rvprop="ids|content",
            rvslots="main",
            redirects="1",
        )
        for req in batch:
            p = pages.get(req)
            if p is None or "missing" in p:
                pwb.warning(f"en 页 {req} 不存在（比对间隙被删？），跳过")
                continue
            final_title = p["title"]
            if p["ns"] != 0:
                add(
                    f"{link(req, 'en')}：英文终态页 {link(final_title, 'en')} 不在主空间"
                )
                pwb.warning(f"en 终态页 {final_title} 不在主空间，跳过 {req}")
                continue
            final_key = normalize(final_title)
            if final_key != normalize(req):
                pwb.info(f"en {req} 已重定向到终态 {final_title}")
            if final_key in cov.covered or final_key in cov.conflicts:
                pwb.warning(f"en 终态页 {final_title} 已被认领，跳过 {req}")
                continue
            if final_key in zh_titles or final_key in done_en:
                pwb.warning(f"en 终态页 {final_title} 已在 zh 或本轮处理，跳过 {req}")
                continue
            page = _resolve_zh_target(zh, final_title)
            if page is None:
                continue
            text = build_text(page_text(p), final_title)
            done_en.add(final_key)
            if config.simulate:
                pwb.info(f"将搬运 {final_title}")
                continue
            page.text = text
            if save_new_page(page, build_summary(final_title)):
                pwb.info(f"已搬运 {final_title}")


def main() -> None:
    script_args()
    en = pwb.Site("en", "re0")
    zh = zh_site()
    en_titles = {
        normalize(p.title()) for p in en.allpages(namespace=0, filterredir=False)
    }
    zh_titles = {normalize(p.title()) for p in zh.allpages(namespace=0)}
    if not en_titles:
        raise ValueError("英文站主空间快照为空，保留上次报告")
    missing = sorted(en_titles - zh_titles)
    pwb.info(f"en {len(en_titles)} 页，zh {len(zh_titles)} 页，缺失 {len(missing)} 页")
    if not missing:
        maintenance.complete()
        return
    # zh [[en:X]] 覆盖图：缺失标题里已被覆盖的改建重定向，不搬内容
    cov = collect_covered(zh, en)
    # 先按 zh 解析剔除跨站/非主空间目标，避免把 interwiki 标题送进 zh 查询或建页。
    candidates = [t for t in missing if _resolve_zh_target(zh, t) is not None]
    still_missing = recheck_missing(zh, candidates)
    to_redirect = [t for t in still_missing if t in cov.covered]
    to_copy = [
        t for t in still_missing if t not in cov.covered and t not in cov.conflicts
    ]
    pwb.info(
        f"搬运 {len(to_copy)} 页，建重定向 {len(to_redirect)} 页，"
        f"争用跳过 {len([t for t in still_missing if t in cov.conflicts])} 页"
    )
    _create_redirects(zh, to_redirect, cov.covered)
    _copy_pages(en, zh, to_copy, zh_titles, cov)
    maintenance.complete()


if __name__ == "__main__":
    main()
