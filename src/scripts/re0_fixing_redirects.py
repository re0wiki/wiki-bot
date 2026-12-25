"""把源码中指向重定向的 [[链接]] 改写为最终目标（高效版 fixing_redirects）。

pywikibot 自带 fixing_redirects 对每页每个链接逐条发 API 查询
（实测 ~6 请求/页、单轮 ~1.5 万请求，2026-08-13 触发 Cloudflare 429，
见 docs/cloudflare-429.md）。本脚本与页面数线性、与链接数无关：
1. site.allpages(filterredir=True, content=True) 批量拉重定向页源码
   （50 页/批，~8k 重定向 ≈ 160 次），从 #REDIRECT 行本地解析重定向表
   （不碰 Fandom 派生表——allredirects 只回 fromid，且派生表有脏数据前科）；
2. 生成器 preload 批量拉正文页源码（50 页/批，2600 页 ≈ 52 次；注意
   -start: 生成器本身不含重定向页，所以重定向表必须单独拉）；
3. 链接从源码解析 [[...]]（不用 prop=links：{{Init}} 等模板的存在性探测
   会进链入链出表造成虚增，且只有源码字面链接才可能被改写）。
单轮总请求 ~210 次 + 少量写（原 ~1.5 万）。

改写规则移植自 pywikibot fixing_redirects.replace_links（保留显示文本）。
不做：已删页面的 moved_target 处理（本站无删在用重定向的习惯）。
不碰：重定向页自身（#REDIRECT 行归 redirect-do）、分类/文件/媒体链接
（不带冒号前缀的不在 links 表，原脚本也不处理）。
"""

import sys
from pathlib import Path

import regex as re

import pywikibot as pwb
from pywikibot import config
from pywikibot.exceptions import EditConflictError
from pywikibot.pagegenerators import GeneratorFactory
from pywikibot.tools import first_lower, first_upper

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.jobs.starts import MEDIAWIKI_JS
from src.wiki_cli import script_args, zh_site
from src.wiki_text import active_text, normalize

SUMMARY = "机器人：修正重定向"

# 与 jobs/starts.py 的 ns_more 同步（main/project/template/category/module/mediawiki）
REDIRECT_NAMESPACES = (0, 4, 10, 14, 828, 8)


def is_interwiki(site, title: str) -> bool:
    """isInterwikiLink 的无网络替代：只比对第一个冒号前缀，不构造目标 Site。

    site.isInterwikiLink 会为命中的跨站前缀构造目标 APISite，其 __init__
    固定 login(cookie_only=True) 发 userinfo 请求——本站 interwikimap 有
    135 个外站前缀（wikipedia/wp 等指向 en.wikipedia.org，2026-09-05 实测
    墙内不可达，每轮运行触发 SSL 重试直至崩溃）。语义与 Link.parse_site
    等价（同样只看第一个冒号前缀）。
    """
    t = title.lstrip(": ")
    if ":" not in t:
        return False
    prefix = t[: t.index(":")].lower()
    if site.namespaces.lookup_name(prefix):
        return False
    if prefix in site.family.langs:
        return prefix != site.code
    return prefix in {e["prefix"] for e in site.siteinfo["interwikimap"]}


def extract_redirects(pages) -> dict[str, tuple[str, str | None]]:
    """从预载页面内容提取重定向表 {重定向标题: (目标标题, 锚点)}（未解链）。"""
    raw = {}
    for page in pages:
        m = page.site.redirect_regex.match(page.text)
        if not m:
            continue
        title, _, frag = m[1].partition("#")
        title = title.strip()
        if not title or title.startswith(":"):
            continue
        if is_interwiki(page.site, title):
            continue  # 跨站重定向目标，不改写指向它的链接
        raw[page.title()] = (normalize(title), frag or None)
    return raw


def resolve_chains(
    raw: dict[str, tuple[str, str | None]],
) -> dict[str, tuple[str, str | None]]:
    """传递闭包：{重定向标题: (最终标题, 锚点)}。环（含自环）整链丢弃。

    链上锚点取首个出现的（A→B#f1、B→C 时 A 的意图是 B#f1，改写为 C#f1）。
    双重重定向本是 redirect-do 每天修的对象，链通常极短。
    """
    out = {}
    for start in raw:
        seen = set()
        cur = start
        frag = None
        while cur in raw and cur not in seen:
            seen.add(cur)
            cur, f = raw[cur]
            if frag is None:
                frag = f
        if cur in seen:
            continue
        out[start] = (cur, frag)
    return out


def build_skip_prefixes(site) -> set[str]:
    """分类/文件/媒体命名空间的所有名字（小写）：不带冒号前缀的这类链接不改写。"""
    prefixes = set()
    for ns_id in (-2, 6, 14):
        ns = site.namespaces[ns_id]
        names = [ns.custom_name, ns.canonical_name, *ns.aliases]
        prefixes.update(n.lower() for n in names if n)
    return prefixes


def _replacement_title(final_title: str, link_text: str) -> str:
    """按上游规则让目标首字母跟随显示文本的大小写。"""
    if link_text[0].isupper() or link_text[0].isdigit():
        return final_title
    return first_lower(final_title)


def _target_section(section: str, final_frag: str | None) -> str:
    return section or (f"#{final_frag}" if final_frag else "")


def _can_merge_linktrail(
    new_title: str, new_section: str, link_text: str, linktrail: str
) -> bool:
    """目标前缀加链接尾字符已能表达显示文本时，可用裸链接形式。"""
    return (
        not new_section
        and len(new_title) <= len(link_text)
        and first_upper(link_text[: len(new_title)]) == first_upper(new_title)
        and re.sub(linktrail, "", link_text[len(new_title) :]) == ""
    )


def resolve_link(
    title: str,
    section: str,
    label: str | None,
    trail: str,
    final_title: str,
    final_frag: str | None,
    linktrail: str,
) -> str | None:
    """构造替换链接文本；None = 不改写。规则移植自上游 replace_links。

    与上游的一处有意差异：链接无锚点而重定向目标带锚点时，保留目标锚点
    （上游会丢弃）。
    """
    if section and final_frag:
        return None  # 双侧都有锚点，跳过（上游同款）
    link_text = label if label else title
    if trail:
        link_text += trail
    new_title = _replacement_title(final_title, link_text)
    new_section = _target_section(section, final_frag)
    if new_title == link_text and not new_section:
        return f"[[{new_title}]]"
    if _can_merge_linktrail(new_title, new_section, link_text, linktrail):
        k = len(new_title)
        return f"[[{link_text[:k]}]]{link_text[k:]}"
    return f"[[{new_title}{new_section}|{link_text}]]"


def _editable_link_title(text: str, m, site) -> str | None:
    """返回可处理的链接标题；空标题与跨站链接返回 None（禁用区由调用方筛除）。"""
    title = m["title"].strip()
    if not title or is_interwiki(site, title):
        return None
    return title


def _needs_colon(title: str, skip_prefixes: set[str]) -> bool:
    """目标在分类/文件/媒体命名空间时须带前导冒号，保持文本链接不归类/嵌图。"""
    t = title.lstrip(": ")
    ns_prefix = t.split(":", 1)[0].lower() if ":" in t else None
    return ns_prefix in skip_prefixes


def _resolve_match(m, title: str, rmap: dict, site, skip_prefixes: set[str]):
    """按单个链接匹配构造改写结果；未命中或应跳过返回 None。"""
    had_colon = title.startswith(":")
    if had_colon:
        title = title[1:].lstrip()
    ns_prefix = title.split(":", 1)[0].lower() if ":" in title else None
    if not had_colon and ns_prefix in skip_prefixes:
        return None
    hit = rmap.get(normalize(title))
    if not hit:
        return None
    newlink = resolve_link(
        title,
        m["section"] or "",
        m["label"],
        m["trail"],
        *hit,
        site.linktrail(),
    )
    if newlink and (had_colon or _needs_colon(hit[0], skip_prefixes)):
        newlink = "[[" + ":" + newlink[2:]
    return newlink


def rewrite_links(
    text: str, rmap: dict[str, tuple[str, str | None]], site, skip_prefixes: set[str]
):
    """返回 (newtext, changes)，changes 是 (旧文本, 新文本) 列表。"""
    link_re = re.compile(
        r"\[\[(?P<title>[^\]\|#]*)(?P<section>#[^\]\|]*)?"
        r"(\|(?P<label>[^\]]*))?\]\](?P<trail>" + site.linktrail() + ")"
    )
    masked = active_text(text)
    out = []
    curpos = 0
    changes = []
    for m in link_re.finditer(text):
        # 整段均在注释/nowiki/pre 等掩蔽区外才处理，避免部分落在禁用区。
        if masked[m.start() : m.end()] != m.group(0):
            continue
        title = _editable_link_title(text, m, site)
        if title is None:
            continue
        newlink = _resolve_match(m, title, rmap, site, skip_prefixes)
        if newlink is None:
            continue
        out.append(text[curpos : m.start()])
        out.append(newlink)
        curpos = m.end()
        changes.append((m.group(0), newlink))
    if not changes:
        return text, changes
    out.append(text[curpos:])
    return "".join(out), changes


def load_redirect_context(site):
    """拉取一次与 re0_fixing_redirects 同源的重定向闭包表与跳过前缀。"""
    redirect_pages = (
        p
        for ns in REDIRECT_NAMESPACES
        for p in site.allpages(namespace=ns, filterredir=True, content=True)
    )
    rmap = resolve_chains(extract_redirects(redirect_pages))
    return rmap, build_skip_prefixes(site)


def main() -> None:
    factory = GeneratorFactory()
    script_args(factory)
    site = zh_site()
    gen = factory.getCombinedGenerator(preload=True)
    assert gen is not None  # -start: 系列参数必定给出生成器
    rmap, skip_prefixes = load_redirect_context(site)
    pwb.info(f"重定向表 {len(rmap)} 条（闭包解析后）")
    pages: list[pwb.page.BasePage] = list(gen)
    pwb.info(f"扫描 {len(pages)} 页")
    fixed_pages = fixed_links = 0
    for page in pages:
        if page.site != site:
            pwb.warning(f"跳过外站页面：{page}")
            continue
        if re.match(MEDIAWIKI_JS, page.title(), re.IGNORECASE):
            continue
        if normalize(page.title()) in rmap:
            continue  # 重定向页自身不碰（#REDIRECT 行归 redirect-do）
        raw_text = page.text
        newtext, changes = rewrite_links(raw_text, rmap, site, skip_prefixes)
        if not changes:
            continue
        for old, new in changes:
            pwb.info(f"{page.title()}: {old} -> {new}")
        if config.simulate:
            fixed_pages += 1
            fixed_links += len(changes)
            continue  # -s 干跑：不调用 save，避免 csrf/登录请求
        revid = page.latest_revision.revid  # 与 raw_text 对应的已读修订
        page.text = newtext
        try:
            page.save(summary=SUMMARY, bot=True, baserevid=revid, nocreate=True)
        except EditConflictError:
            pwb.warning(f"{page.title()} 并发编辑冲突，跳过不覆盖")
            continue
        fixed_pages += 1
        fixed_links += len(changes)
    pwb.info(f"改写 {fixed_pages} 页 / {fixed_links} 处链接")


if __name__ == "__main__":
    main()
