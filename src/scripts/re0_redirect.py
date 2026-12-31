"""给 `前缀:词干` 页创建裸词干重定向，范围见 docs/wiki-structure.md「标题、收录与搬运」。

只取标题，同词干保留生成器中最先出现的目标。用 zh 主空间 allpages 标题集
判断缺页，不逐页查 exists()，也不依赖登录后的 titles 高限额（见 docs/wiki-api.md）。
模拟和正式共用站点与命名空间检查：排除真实命名空间和跨站前缀，源与目标
都须解析为本站主空间。正式只用 createonly=True 新建，不覆盖并发创建的页。
"""

import sys
from pathlib import Path

import regex as re

import pywikibot as pwb
from pywikibot import config, maintenance
from pywikibot.exceptions import (
    InvalidTitleError,
    PageCreatedConflictError,
    SiteDefinitionError,
)
from pywikibot.pagegenerators import GeneratorFactory

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.reports import add, link, literal
from src.wiki_cli import script_args, zh_site
from src.wiki_text import normalize

REGEX = re.compile(r".+?:(.+)")


def _norm_prefix(prefix: str) -> str:
    """对齐 Namespace.normalize_name：下划线转空格并去首尾空白后转小写。"""
    return prefix.replace("_", " ").strip().lower()


def collect_stems(titles) -> dict[str, str]:
    """词干（规范化） -> 前缀页标题。同词干保留排序最前的。"""
    out: dict[str, str] = {}
    for title in titles:
        if (m := REGEX.fullmatch(title)) and (stem := m.group(1)):
            out.setdefault(normalize(stem), title)
    return out


def all_ns_prefixes(site) -> set[str]:
    """所有命名空间的名字（小写）：词干含这些前缀的属于其他命名空间，跳过。"""
    prefixes = set()
    for ns in site.namespaces.values():
        names = [ns.custom_name, ns.canonical_name, *ns.aliases]
        prefixes.update(_norm_prefix(n) for n in names if n)
    return prefixes


def interwiki_prefixes(site) -> set[str]:
    """跨语言与跨站链接前缀（小写）：词干带这些前缀会被 pwb.Page 解析到外站。"""
    prefixes = {_norm_prefix(str(lang)) for lang in site.family.langs}
    prefixes.update(
        _norm_prefix(e["prefix"]) for e in site.siteinfo.get("interwikimap", [])
    )
    prefixes.discard("")
    return prefixes


def resolve_redirect_target(
    site,
    stem: str,
    target: str,
    blocked_prefixes: set[str] | None = None,
) -> tuple[pwb.Page, pwb.Page] | None:
    """预览与正式共用的目标判定：本站主空间源与目标、非本地拦截前缀。"""
    if blocked_prefixes is None:
        blocked_prefixes = all_ns_prefixes(site) | interwiki_prefixes(site)
    for name in (stem, target):
        if ":" in name:
            prefix = _norm_prefix(name.split(":", 1)[0])
            if not prefix or prefix in blocked_prefixes:
                add(f"{literal(stem)} → {link(target)}：词干含真实命名空间或跨站前缀")
                pwb.warning(f"重定向标题 {name} 属其他命名空间或跨站前缀，跳过")
                return None
    try:
        page = pwb.Page(site, stem)
        target_page = pwb.Page(site, target)
        # Page 到首次访问 site / namespace 才会解析链接，此处仍可能抛标题异常。
        if any(p.site != site or int(p.namespace()) != 0 for p in (page, target_page)):
            add(f"{literal(stem)} → {link(target)}：源或目标不在本站主空间")
            pwb.warning(f"重定向源或目标非本站主空间，拒绝写入: {stem} -> {target}")
            return None
    except (InvalidTitleError, SiteDefinitionError, ValueError) as e:
        add(f"{literal(stem)} → {link(target)}：重定向标题无效")
        pwb.warning(f"重定向源或目标标题非法，跳过 {stem} -> {target}: {e}")
        return None
    return page, target_page


def save_new_redirect(
    site, stem: str, target: str, *, blocked_prefixes: set[str] | None = None
) -> bool:
    """仅以 createonly 新建主空间重定向；非本站主空间或并发已存在时跳过。"""
    resolved = resolve_redirect_target(site, stem, target, blocked_prefixes)
    if resolved is None:
        return False
    page, _ = resolved
    page.text = f"#REDIRECT [[{target}]]"
    try:
        page.save(summary=f"{stem} -> {target}", bot=True, createonly=True)
        return True
    except PageCreatedConflictError:
        pwb.warning(f"词干页已被并发创建，跳过: {stem}")
        return False


def main() -> None:
    factory = GeneratorFactory()
    script_args(factory)
    site = zh_site()
    gen = factory.getCombinedGenerator()  # 只要标题，不预载内容
    assert gen is not None  # -start: 系列参数必定给出生成器
    stem_to_prefixed = collect_stems(page.title() for page in gen)
    zh_titles = {normalize(p.title()) for p in site.allpages(namespace=0)}
    missing = [s for s in stem_to_prefixed if s not in zh_titles]
    blocked_prefixes = all_ns_prefixes(site) | interwiki_prefixes(site)
    created = 0
    for stem in missing:
        prefixed = stem_to_prefixed[stem]
        if config.simulate:
            if (
                resolve_redirect_target(site, stem, prefixed, blocked_prefixes)
                is not None
            ):
                pwb.info(f"将创建 {stem} -> {prefixed}")
                created += 1
        elif save_new_redirect(site, stem, prefixed, blocked_prefixes=blocked_prefixes):
            created += 1
    pwb.info(
        f"词干 {len(stem_to_prefixed)} 个，缺失 {len(missing)} 个，创建 {created} 个重定向"
    )
    if stem_to_prefixed:
        maintenance.complete()


if __name__ == "__main__":
    main()
