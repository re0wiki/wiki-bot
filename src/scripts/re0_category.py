"""把 en 站主空间分类经 wiki 上映射同步到 zh 页面源码（re0_category）。

映射表在 wiki 上（不进仓库，人工维护）：
- 主映射：zh 中文分类页源码里的 [[en:Category:X]] → en 名 X 映射到该页分类名；
- 交叉校验：en 名分类页（Category:X）挂 {{Category redirect|中文名}}，
  与主映射不一致即冲突——进报告，不猜测。

同步（zh 侧驱动，与 audit_langlinks 同向；每轮全量 diff、幂等、无本地状态）：
1. zh 主空间非重定向页两阶段取源码 + revid + prop=categories（50/批同一请求）；
2. 无有效 [[en:X]] 的页只清理受管残留；en 取数失败、缺页不做删除；
3. desired = 映射(en 页 prop=categories&redirects=1 的分类) − 不同步集合 −
   Init 覆盖集（INIT_CATS：映射目标属 Init 前缀×后缀矩阵的不写入，逐页检查
   registered、缺失进报告页 == Init 覆盖缺失 == 节——缺失即页面未归位/缺前缀，
   归 move/人工；本任务在 move 之前运行，同周期新搬运页会短暂出现一轮，
   持续存在才需人工）− 页外带入分类
   （registered − 源码行：模板已提供的不写源码行，避免双重来源；Init 前缀分类
   机制保留，与本任务互补——Init 管标题可判定的结构基线，本任务管 en 数据驱动
   的内容分类）；
4. 受管集合 = 有效同步映射的键 ∪ 其值（排除项 en 键对应的非同步映射不把中文值
   纳入受管，除非该中文值仍被未排除 en 键的有效映射使用）：源码中受管分类行整体按
   desired 重写
   （en 名残留行随之归一，重复受管行随之去重），不受管的源码分类行（人工添加、
   新搬运待整理/机翻待校对等）不碰；保存绑定快照 revid（baserevid），
   编辑冲突时重读源码与 registered 分类重算一次，仍冲突则响亮失败；
5. 不同步集合 = Category:自动清空分类 成员 ∪ TRACKING_CATEGORIES：
   en 名分类页挂 [[Category:自动清空分类]] 即声明不同步（优先于 interwiki
   映射——分类页的 en 链接同时是读者导航，语义 1:N 的如 图库↔Image Gallery
   保留链接但不同步），且其 en 名源码残留行一律清除（本任务吸收原
   cat-image-gallery/cat-relationships 两专职任务的清空职能）；中文分类页
   自身挂该分类时，其中文分类名也不写回 desired（目标在排除集不加回），
   结果与原文相同则不保存；仅 en 键在排除集时，映射仅供读者导航，不因此清除
   对应中文分类行。TRACKING_CATEGORIES 是 en 站 MW 追踪分类（解析器带入、非内容），
   完整清单再生成规程见常量注释；
6. 未映射 en 分类与映射冲突写分类报告，同时用终态映射重算重复认领；含冲突 en 的
   页面整轮保持现状，不按未映射或待删除项处理，冲突解除后下轮自动追平。

人工不要手动增删页面底部的受管分类行（下轮会被改回）——与译名工作流同型，
改分类 = 改 wiki 上的映射页。zh 侧分类改名 = 移动中文分类页 + 改 en 名页的
redirect 目标，下轮本任务把成员页源码行全部改写为新名。

不做：分类树组织（人工大致随 en，见 docs/wiki-structure.md）；搬运与翻译不引入
en 分类行。翻译保留 zh 原分类，由本任务按映射更新受管行。
取数依赖 en prop=categories 派生表（en 分类多由模板带入，
扫源码无效），单页取数失败/缺失时保持该页现状不删。
"""

import re
import sys
from collections import Counter
from functools import partial
from pathlib import Path

import wikitextparser as wtp

import pywikibot as pwb
from pywikibot import config
from pywikibot.exceptions import EditConflictError

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src import reports
from src.scripts.re0_transferbot import resolve_claims
from src.wiki_cli import script_args, zh_site
from src.wiki_read import (
    category_lists,
    category_targets,
    page_text,
    query_pages,
    read_namespace,
)
from src.wiki_text import active_text, en_title, en_titles, normalize

SUMMARY = "机器人：自英文站同步分类"

# 不同步信号：en 名分类页源码挂 [[Category:自动清空分类]]（zh 站既有惯例，
# 见该分类页说明），在映射扫描同一趟源码里检出。
AUTOEMPTY_CAT = "自动清空分类"
AUTOEMPTY_RE = re.compile(
    r"\[\[(?:Category|分类|分類):自动清空分类\s*(?:\|[^\]]*)?\]\]"
)

# en 站 MW 追踪分类（解析器带入、非内容分类，一律豁免同步与报告）。
# 清单 = en Special:TrackingCategories 正表（2026-09-30 浏览器渲染实测，
# 36 条；Fandom api.php 无 list=trackingcategories 模块，/wiki/ HTML 路径有
# Cloudflare 挑战，只能渲染获取）。MW 升级新增追踪分类时以报告页漏出的
# 未映射条目为信号，人工补入本表。
TRACKING_CATEGORIES: frozenset[str] = frozenset(
    {
        "Hidden categories",
        "Indexed pages",
        "Noindexed pages",
        "Pages containing omitted template arguments",
        "Pages transcluding nonexistent sections",
        "Pages using ISBN magic links",
        "Pages using deprecated categorytree parameters",
        "Pages using deprecated enclose attributes",
        "Pages using deprecated source tags",
        "Pages using duplicate arguments in template calls",
        "Pages using the EasyTimeline extension",
        "Pages where expansion depth is exceeded",
        "Pages where node count is exceeded",
        "Pages where template include size is exceeded",
        "Pages where the unstrip depth limit is exceeded",
        "Pages where the unstrip size limit is exceeded",
        "Pages which use = as a template",
        "Pages with TemplateStyles errors",
        "Pages with broken file links",
        "Pages with ignored display titles",
        "Pages with image sizes containing extra px",
        "Pages with invalid behavior switches",
        "Pages with invalid language codes",
        "Pages with math errors",
        "Pages with math render errors",
        "Pages with non-numeric formatnum arguments",
        "Pages with reference errors",
        "Pages with script errors",
        "Pages with syntax highlighting errors",
        "Pages with template loops",
        "Pages with too many expensive parser function calls",
        "Pages that use a deprecated format of the chem tags",
        "Pages that use a deprecated format of the math tags",
        "Pages that use extended references",
        "Scribunto modules with errors",
        "TemplateStyles stylesheets with errors",
    }
)


# Init 覆盖分类：运行时从 wiki 侧 Module:Title/Module:Init 源码解析
# （前缀/后缀数组与无前缀回退词的唯一权威在 wiki，仓库不存副本）。
# 解析失败即响亮报错——wiki 侧格式变更必须人工感知。
def parse_init_cats(module_title_src: str, module_init_src: str) -> frozenset[str]:
    """Module:Title 的 prefixes/suffixes 数组 + Module:Init 的回退词 →
    Init 覆盖分类全集（前缀 ∪ 回退词 ∪ 前缀×后缀矩阵）。"""

    def array(name: str) -> list[str]:
        m = re.search(rf"local {name} = \{{([^}}]*)\}}", module_title_src)
        assert m, f"Module:Title 的 {name} 数组解析失败"
        items = re.findall(r"'([^']+)'", m.group(1))
        assert items, f"Module:Title 的 {name} 数组为空"
        return items

    m = re.search(r"else\s*c = '([^']+)'", module_init_src)
    assert m, "Module:Init 的无前缀回退词解析失败"
    prefixes, suffixes = array("prefixes"), array("suffixes")
    return frozenset(
        [*prefixes, m.group(1), *(p + s for p in prefixes for s in suffixes)]
    )


# 分类命名空间写法集合（与 site.namespaces[14] 的 canonical/别名手工同步）：
# Category 为 canonical，分类/分類 为简繁别名。行首冒号形式（[[:Category:X]]）
# 是内联链接而非归类，排除；行前有空格是 preformatted 文本，本就不构成归类。
CAT_LINE_RE = re.compile(
    r"(?im)^\[\[(?:Category|分类|分類):([^\]\|\n]+)(?:\|[^\]\n]*)?\]\][ \t]*(?:\x0d?\n|\Z)"
)
LANGLINK_LINE_RE = re.compile(r"(?im)^\[\[(?:pt-br|de|en|es|fr|it|ko|nl|pl|ru|uk):")
CAT_RD_RE = re.compile(
    r"\{\{\s*[Cc]ategory[ _]redirect\s*\|\s*([^}|]+?)\s*(?:\|[^}]*)?\}\}"
)


def parse_en_link(text: str) -> str | None:
    title = en_title(text)
    return normalize(title) if title else None


def _standalone(text, pattern):
    """只认顶层原文行，避免删除注释、禁用区或模板参数中的分类。"""
    if not pattern.search(text):
        return
    active = active_text(text)
    parsed = wtp.parse(active)
    spans = [
        obj.span
        for obj in (*parsed.templates, *parsed.parser_functions, *parsed.parameters)
    ]
    for match in pattern.finditer(text):
        if active[match.start() : match.end()] != match[0]:
            continue
        if not any(start <= match.start() < end for start, end in spans):
            yield match


def find_autoempty(cat_pages: dict[str, str]) -> set[str]:
    """挂 [[Category:自动清空分类]] 的分类页名（归一化）：不同步 + 残留清空。"""
    return {
        normalize(name)
        for name, text in cat_pages.items()
        if AUTOEMPTY_RE.search(active_text(text))
    }


def _category_link(name, lang="zh"):
    return reports.link("Category:" + name, lang)


def claim_category_mappings(cat_pages):
    """收集 interwiki 声称、redirect 与直接冲突。"""
    cat_pages = {normalize(name): text for name, text in cat_pages.items()}
    mapping = {}
    redirects = {}
    conflicts = []
    conflicted = set()
    for name, text in cat_pages.items():
        en_links = {
            normalize(t.partition(":")[2])
            for t in en_titles(text)
            if t.lower().startswith("category:") and t.partition(":")[2].strip()
        }
        if len(en_links) > 1:
            links = "、".join(_category_link(n, "en") for n in sorted(en_links))
            conflicts.append(f"{_category_link(name)} 有多个 en 链接：{links}")
            conflicted.update(en_links)
        for en_name in en_links:
            if en_name in mapping and mapping[en_name] != name:
                conflicts.append(
                    f"{_category_link(en_name, 'en')} 被多个分类声称："
                    f"{_category_link(mapping[en_name])} 与 {_category_link(name)}"
                )
                conflicted.add(en_name)
            mapping.setdefault(en_name, name)
        if m := CAT_RD_RE.search(active_text(text)):
            redirects[name] = normalize(m.group(1))
    return mapping, redirects, conflicts, conflicted


def build_mapping_hints(mapping, redirects, cat_pages, claimed):
    """生成 redirect 缺失、待建与孤立提示。"""
    hints = []
    for en_name, zh_name in sorted(mapping.items()):
        if en_name == zh_name or en_name in redirects:
            continue
        if en_name in cat_pages:
            hints.append(
                f"{_category_link(en_name)} 存在但缺 <nowiki>{{{{Category redirect}}}}</nowiki>"
            )
        else:
            hints.append(
                f"{_category_link(en_name)} 待建"
                f"（挂 <nowiki>{{{{Category redirect|{zh_name}}}}}</nowiki>）"
            )
    for name in sorted(redirects):
        if name not in claimed:
            hints.append(f"软重定向 {_category_link(name)} 无 interwiki 映射对应")
    return hints


def build_mapping(
    cat_pages: dict[str, str],
) -> tuple[dict[str, str], list[str], list[str], set[str]]:
    """从分类页源码建映射。返回 (有效映射, 冲突清单, 提示清单, 冲突 en 集)。

    cat_pages: {分类名（不含 Category: 前缀）: 源码}。
    冲突：interwiki 与 category redirect 不一致、同一 en 名被多个中文页声称、
    单页多个不同 en 链接。提示：redirect 缺页/缺 redirect/redirect 无 interwiki
    对应——均是映射维护的待办信号。
    """
    mapping, redirects, conflicts, conflicted = claim_category_mappings(cat_pages)
    for en_name, zh_name in sorted(mapping.items()):
        if en_name in redirects and redirects[en_name] != zh_name:
            conflicts.append(
                f"{_category_link(en_name)}：interwiki 映射到 {_category_link(zh_name)}，"
                f"软重定向指向 {_category_link(redirects[en_name])}"
            )
            conflicted.add(en_name)
    claimed = set(mapping)
    mapping = {en: zh for en, zh in mapping.items() if en not in conflicted}
    hints = build_mapping_hints(mapping, redirects, cat_pages, claimed)
    return mapping, conflicts, hints, conflicted


def unmapped_categories(en_cats, mapping, excluded, conflicted):
    """缺映射且未豁免的 en 分类。"""
    return [
        c
        for c in en_cats
        if c not in mapping and c not in excluded and c not in conflicted
    ]


def source_category_state(text, managed, excluded):
    """收集源码分类、待清空分类及受管行出现次数（统一按规范名比较）。"""
    source_lines = [
        normalize(m.group(1).strip()) for m in _standalone(text, CAT_LINE_RE)
    ]
    source_names = set(source_lines)
    current = source_names & managed
    purged = source_names & excluded
    managed_counts = Counter(n for n in source_lines if n in managed)
    return source_names, current, purged, managed_counts


def desired_categories(source_names, registered, en_cats, mapping, excluded, init_cats):
    """计算应写源码的分类与 Init 带入缺失报告（目标在排除集的不写回也不报 Init）。"""
    registered_norm = {normalize(r) for r in registered}
    non_source = registered_norm - source_names
    desired = {
        mapping[c]
        for c in en_cats
        if c in mapping
        and c not in excluded
        and mapping[c] not in excluded
        and mapping[c] not in init_cats
    } - non_source
    init_missing = [
        mapping[c]
        for c in en_cats
        if c in mapping
        and c not in excluded
        and mapping[c] not in excluded
        and mapping[c] in init_cats
        and mapping[c] not in registered_norm
    ]
    return desired, init_missing


def is_synchronized(current, desired, purged, managed_counts) -> bool:
    """分类集合、待清空项与重复行均已收敛。"""
    return (
        current == desired
        and not purged
        and all(c == 1 for c in managed_counts.values())
    )


def insert_category_text(text, insert_text, managed, excluded):
    """删受管/待清空行，在首个删除位或页尾插入目标分类。"""
    parts, cur, placed = [], 0, False
    for m in _standalone(text, CAT_LINE_RE):
        name = normalize(m.group(1).strip())
        if name not in managed and name not in excluded:
            continue
        parts.append(text[cur : m.start()])
        if not placed:
            parts.append(insert_text)
            placed = True
        cur = m.end()
    parts.append(text[cur:])
    new_text = "".join(parts)
    if placed:
        return new_text
    if lm := next(_standalone(new_text, LANGLINK_LINE_RE), None):
        return new_text[: lm.start()] + insert_text + new_text[lm.start() :]
    if not new_text.endswith("\n"):
        new_text += "\n"
    return new_text + insert_text


def compute_sync(
    text: str,
    registered: set[str],
    en_cats: list[str],
    mapping: dict[str, str],
    managed: set[str] | frozenset[str],
    excluded: set[str] | frozenset[str],
    init_cats: set[str] | frozenset[str],
    conflicted: set[str] | frozenset[str] = frozenset(),
) -> tuple[str | None, set[str], set[str], list[str], list[str]]:
    """计算同步后的新源码。返回 (new_text|None, added, removed, unmapped, init_missing)。

    new_text 为 None 表示无需改动。unmapped 是缺映射且未豁免的 en 分类。
    excluded（自动清空分类成员 ∪ MW 追踪分类）优先于 mapping，其源码行
    一律清除（残留清空职能）；映射目标自身在 excluded 的也不加回 desired。
    仅 en 键在 excluded 的映射退为读者导航用的非同步映射：不驱动 desired，
    其中文目标也不因该映射受管（仍被其他未排除 en 键映射的目标除外）。
    结果与原文相同不发保存。映射目标属 init_cats 的不写入，仅当
    registered 缺失时记入 init_missing 报告。受管源码行重复（集合比对
    不可见）同样视为需改动——重写删全部受管行、按 desired 去重插入。
    含任一冲突 en 的页面整轮保持现状，避免冲突目标与有效 managed 重叠时
    既有的相关分类行被 desired/删除/去重路径误伤；冲突解除后下轮自动追平。
    """
    unmapped = unmapped_categories(en_cats, mapping, excluded, conflicted)
    if set(en_cats) & set(conflicted):
        return None, set(), set(), unmapped, []
    active_targets = {zh for en_key, zh in mapping.items() if en_key not in excluded}
    retired_targets = {
        zh for en_key, zh in mapping.items() if en_key in excluded
    } - active_targets
    effective_managed = set(managed) - retired_targets
    source_names, current, purged, managed_counts = source_category_state(
        text, effective_managed, excluded
    )
    desired, init_missing = desired_categories(
        source_names, registered, en_cats, mapping, excluded, init_cats
    )
    if is_synchronized(current, desired, purged, managed_counts):
        return None, set(), set(), unmapped, init_missing
    removed = (current - desired) | purged
    added = desired - current
    insert_text = "".join(f"[[Category:{n}]]\n" for n in sorted(desired))
    new_text = insert_category_text(text, insert_text, effective_managed, excluded)
    if new_text == text:
        return None, set(), set(), unmapped, init_missing
    return new_text, added, removed, unmapped, init_missing


def source_reports(zh_pages, targets):
    """用分类扫描的终态重算认领，包括已有同名重定向、不再触发搬运的页面。"""
    claims = {
        title: source
        for title, (text, _, _) in zh_pages.items()
        if (source := parse_en_link(text))
    }
    conflicts = resolve_claims(claims, targets).conflicts
    rows = [
        (
            "item",
            reports.MANUAL,
            f"{reports.link(source, 'en')} 被多个中文页认领：{'、'.join(map(reports.link, titles))}",
        )
        for source, titles in conflicts.items()
    ]
    missing = [
        f"{reports.link(title)} → {reports.link(source, 'en')}"
        for title, source in sorted(claims.items())
        if "missing" in targets[source]
    ]
    return reports.render("transfer_sync", rows), missing


def build_report(
    unmapped: Counter,
    conflicts: list[str],
    hints: list[str],
    excluded: set[str] | frozenset[str],
    init_missing: dict[str, list[str]],
    missing: list[str] | None = None,
) -> str:
    """报告页内容（确定性输出，无变更不触发编辑）。"""
    lines = [
        "<noinclude>本页由分类同步任务自动维护（有变更才编辑）。[[User:IchiSanNi/reports|查看维护总览]]",
        "",
        (
            "建立映射：在中文分类页加 <nowiki>[[en:Category:X]]</nowiki>，"
            "两站同名时不做跳转；异名时建 en 名分类页挂 {{T|Category redirect|中文名}}。"
            "登记后下轮同步自动生效。"
        ),
        "",
        "== 不同步 ==",
        (
            "以下 en 分类不同步（en 名分类页挂了 [[:Category:自动清空分类]]"
            " 的为人工裁决，其余为 MediaWiki 追踪分类由脚本豁免）；"
            "其源码残留行会被自动清空。新增裁决：把 en 名分类页加入"
            " [[:Category:自动清空分类]]。不同步优先于 interwiki 映射"
            "（分类页的 en 链接同时是读者导航）。"
        ),
        "",
        *(f"* <nowiki>[[en:Category:{name}]]</nowiki>" for name in sorted(excluded)),
        "</noinclude>",
    ]
    sections = [
        reports.subsection(
            "未映射分类",
            [
                f"* {_category_link(name, 'en')}（{count} 个 en 页面使用）"
                for name, count in sorted(
                    unmapped.items(), key=lambda kv: (-kv[1], kv[0])
                )
            ],
        ),
        reports.subsection("映射冲突", [f"* {c}" for c in sorted(conflicts)]),
        reports.subsection(
            "来源缺失（整页暂停同步）", [f"* {item}" for item in sorted(missing or [])]
        ),
        reports.subsection(
            "Init 覆盖缺失",
            [
                f"* {reports.link(page)}（缺 {'、'.join(map(_category_link, sorted(cats)))}）"
                for page, cats in sorted(init_missing.items())
            ],
            "映射目标由 Init 按标题前缀×后缀带入的分类不写入源码；以下页面未登记"
            "对应分类——即未归位或缺前缀。同周期新搬运页会短暂出现一轮即消失"
            "（由 move 归位），持续存在的才需人工处理。",
        ),
        reports.subsection("维护提示", [f"* {h}" for h in sorted(hints)]),
    ]
    return "\n".join(lines) + "\n" + "".join(sections)


def parse_page_snapshot(page: dict) -> tuple[str, set[str], int]:
    """API 页面响应 → (源码, registered 分类, revid)。"""
    rev = page["revisions"][0]
    return (
        rev["slots"]["main"]["content"],
        {c["title"].removeprefix("Category:") for c in page.get("categories", [])},
        rev["revid"],
    )


def load_page_snapshot(site, title: str) -> tuple[str, set[str], int]:
    """冲突后重读单页的最新源码、registered 分类与 revid。"""
    pages = query_pages(
        site,
        [title],
        prop="revisions|categories",
        rvprop="ids|content",
        rvslots="main",
        cllimit="500",
    )
    return parse_page_snapshot(pages[title])


def save_category_page(site, title, result, revid, recompute):
    """绑定快照 revid 保存；冲突时按最新快照重算一次，仍冲突则抛出。"""
    for attempt in range(2):
        page = pwb.Page(site, title)
        page.text = result[0]
        try:
            page.save(summary=SUMMARY, bot=True, baserevid=revid, nocreate=True)
            if pwb.Page(site, title).text.rstrip("\n") != result[0].rstrip("\n"):
                raise RuntimeError(f"分类保存后回读不符：{title}")
            return result
        except EditConflictError:
            if attempt:
                raise
            text, registered, revid = load_page_snapshot(site, title)
            result = recompute(text, registered)
            if result[0] is None:
                return result
            pwb.info(
                f"{title}: 编辑冲突，按最新修订重算 +{sorted(result[1])} -{sorted(result[2])}"
            )
    raise AssertionError("unreachable")


def recompute_category_snapshot(
    text,
    registered,
    *,
    en_cats,
    mapping,
    managed,
    excluded,
    init_cats,
    conflicted,
):
    """编辑冲突后的 zh 新快照重算；新 en 链接没有可靠分类快照时拒绝写入。"""
    cats = []
    if (link := parse_en_link(text)) is not None:
        cats = en_cats.get(link)
        if cats is None:
            raise RuntimeError(f"冲突后 en 页 {link} 无可用分类快照，停止写入")
    return compute_sync(
        text, registered, cats, mapping, managed, excluded, init_cats, conflicted
    )


def sync_category_pages(
    site, zh_pages, targets, mapping, managed, excluded, init_cats, conflicted
):
    """逐页计算并保存分类同步，返回报告数据与实际写入页数。"""
    en_cats = category_lists(targets)
    unmapped: Counter = Counter()
    counted = set()
    init_missing: dict[str, list[str]] = {}
    synced = 0
    for title, (text, registered, revid) in zh_pages.items():
        link = parse_en_link(text)
        cats: list[str] = []
        if link is not None:
            got = en_cats.get(link)
            if got is None:
                pwb.warning(f"en 页 {link} 取数失败或已删除，{title} 保持现状")
                continue
            cats = got
        result = compute_sync(
            text, registered, cats, mapping, managed, excluded, init_cats, conflicted
        )
        # 使用量按 en 快照中的终态页计数，不重复计入别名和多页认领。
        if link and (source := targets[link]["title"]) not in counted:
            counted.add(source)
            unmapped.update(result[3])
        if result[0] is not None:
            pwb.info(f"{title}: +{sorted(result[1])} -{sorted(result[2])}")
            if not config.simulate:
                recompute = partial(
                    recompute_category_snapshot,
                    en_cats=en_cats,
                    mapping=mapping,
                    managed=managed,
                    excluded=excluded,
                    init_cats=init_cats,
                    conflicted=conflicted,
                )
                result = save_category_page(site, title, result, revid, recompute)
            if result[0] is not None:
                synced += 1
        if result[4]:
            init_missing[title] = result[4]
    return unmapped, init_missing, synced


def main():
    script_args()
    zh = zh_site()
    en = pwb.Site("en", "re0")

    # 1. 映射发现与人工不同步清单（zh 分类命名空间全量源码）
    cat_pages = {
        title.removeprefix("Category:"): page_text(page)
        for title, page in read_namespace(zh, 14).items()
    }
    mapping, conflicts, hints, conflicted = build_mapping(cat_pages)
    managed = set(mapping) | set(mapping.values())
    excluded = find_autoempty(cat_pages) | TRACKING_CATEGORIES
    # Init 覆盖集：wiki 侧 Module 源码运行时解析（仓库零副本）
    modules = query_pages(
        zh,
        ["Module:Title", "Module:Init"],
        prop="revisions",
        rvprop="content",
        rvslots="main",
    )
    init_cats = parse_init_cats(
        page_text(modules["Module:Title"]), page_text(modules["Module:Init"])
    )
    pwb.info(
        f"映射 {len(mapping)} 条，冲突 {len(conflicts)} 条，不同步 {len(excluded)} 条，"
        f"Init 覆盖 {len(init_cats)} 类"
    )

    # 2. zh 主空间非重定向页：两阶段取源码 + 已登记分类（同一批请求）
    zh_pages = {
        title: parse_page_snapshot(page)
        for title, page in read_namespace(
            zh, 0, filterredir=False, categories=True
        ).items()
    }
    pwb.info(f"zh 主空间 {len(zh_pages)} 页")

    # 3. en 对应页分类（redirects=1 取最终目标）
    source_titles = sorted(
        {link for text, _, _ in zh_pages.values() if (link := parse_en_link(text))}
    )
    if not cat_pages or not zh_pages or not source_titles:
        raise ValueError("分类或正文快照为空，保留上次报告")
    targets = category_targets(en, source_titles)
    claims, missing = source_reports(zh_pages, targets)
    pwb.info(f"en 对应标题 {len(targets)} 个")

    # 4. 逐页 diff + 写入（无 en 链接的页只做残留清空；保存绑定快照 revid）
    unmapped, init_missing, synced = sync_category_pages(
        zh, zh_pages, targets, mapping, managed, excluded, init_cats, conflicted
    )
    pwb.info(f"同步 {synced} 页；未映射分类 {len(unmapped)} 类")

    # 5. 报告页（有变更才编辑）
    report = build_report(unmapped, conflicts, hints, excluded, init_missing, missing)
    reports.update(zh, "cat_sync", report)
    reports.update(zh, "transfer_sync", claims)
    reports.update(zh, "reports", reports.overview())


if __name__ == "__main__":
    main()
