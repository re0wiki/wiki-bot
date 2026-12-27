"""维护清单的只读取证：渲染后红链、跨页锚点和跨语言冲突来源。"""

import re
from collections import Counter, defaultdict
from urllib.parse import unquote

from bs4 import BeautifulSoup

import pywikibot as pwb
from src import reports
from src.template_cleanup import _KEEP_RE
from src.tools.redlinks_audit import red_targets
from src.wiki_read import page_text, query_pages
from src.wiki_text import active_text, normalize


def read_pages(site, titles, **kwargs):
    return query_pages(
        site, titles, prop="revisions", rvslots="main", rvprop="ids|content", **kwargs
    )


def render(site, page):
    title = page["title"]
    parsed = site.simple_request(
        action="parse", page=title, prop="revid|text|templates", formatversion=2
    ).submit()["parse"]
    if parsed["revid"] != page["revisions"][0]["revid"]:
        raise RuntimeError(f"渲染与源码修订不符：{title}")
    return parsed


def fragments(html: str) -> set[tuple[str, str]]:
    """只检查中文站跨页正文链接，不把同页脚注或外站 URL 当作待改源码。"""
    links = set()
    for a in BeautifulSoup(html, "html.parser").select('a[href^="/zh/wiki/"]'):
        path, _, anchor = str(a["href"]).removeprefix("/zh/wiki/").partition("#")
        if path and anchor and "?" not in path:
            links.add((normalize(unquote(path)), unquote(anchor).replace("_", " ")))
    return links


def section_pairs(text: str, ids: set[str]) -> dict[str, str]:
    """限唯一纯文本标题，紧接同名 R 的英名，且标题确实渲染为锚点。"""
    headings = list(
        re.finditer(r"(?m)^(={2,6}) ([^=\n{}|\[\]<>#~]+) \1$", active_text(text))
    )
    counts = Counter(m[2] for m in headings)
    candidates = defaultdict(list)
    for heading in headings:
        name = heading[2]
        lead = re.match(r"\n\{\{R\|([^|\n{}]+)\|([^|\n{}]+)\|", text[heading.end() :])
        if lead and lead[1] == name:
            candidates[lead[2]].append(name)
    return {
        key: names[0]
        for key, names in candidates.items()
        if len(names) == counts[names[0]] == 1
        and names[0] in ids
        and names[0] + " 2" not in ids
        and key not in ids
    }


def repair_fragments(text: str, choices: dict[str, str]) -> str:
    """只改已核对的带标签、字面目标。保留显示文字、禁用区和 as-is。"""
    active = active_text(text)
    protected = [m.span() for m in _KEEP_RE.finditer(text)]

    def replace(m):
        if active[m.start() : m.end()] != m[0]:
            return m[0]
        if any(start <= m.start() < end for start, end in protected):
            return m[0]
        return choices.get(m[0], m[0])

    return re.sub(r"(?<=\[\[)[^#\[\]|\n]+#[^\[\]|\n]+(?=\|)", replace, text)


def inspect_sources(site, sources):
    targets = defaultdict(set)
    for title, page in sources.items():
        data = render(site, page)
        print(title, data["revid"])
        for red in sorted(red_targets(data["text"])):
            print("  红链", red)
        for template in data["templates"]:
            if not template["exists"]:
                print("  缺模板", template["title"])
        for target, anchor in fragments(data["text"]):
            targets[target].add((title, anchor))
    return targets


def inspect_links(site, sources):
    """返回每个来源页的失效目标及可靠的 R 对照；不能自动对照的保留 None。"""
    targets = inspect_sources(site, sources)
    pages = read_pages(site, targets, redirects=1)
    issues = defaultdict(dict)
    for name, page in pages.items():
        ids = set()
        pairs = {}
        if "missing" not in page:
            soup = BeautifulSoup(render(site, page)["text"], "html.parser")
            ids = {str(node["id"]).replace("_", " ") for node in soup.select("[id]")}
            pairs = section_pairs(page_text(page), ids)
        for title, anchor in sorted(targets[name]):
            if anchor not in ids:
                old = name + "#" + anchor
                new = page["title"] + "#" + pairs[anchor] if anchor in pairs else None
                issues[title][old] = new
                print(f"{title}：{old} → {new or '待核对'}")
    return dict(issues)


def conflicts(report: str):
    """只抽取 reports.events 的多候选行，其他类型仍按原始清单查。"""
    cases = defaultdict(list)
    for line in report.splitlines():
        match = re.match(r"\* \[\[:([^\]]+)\]\]：([a-z-]+) 有多个候选", line)
        if match:
            prefix = "" if match[2] == "zh" else match[2] + ":"
            names = re.findall(rf"\[\[:{prefix}([^\]]+)\]\]", line[match.end() :])
            if len(names) < 2:
                raise ValueError(f"未能解析候选：{line}")
            cases[match[1]].append((match[2], names))
    return dict(cases)


def declarations(text, langs):
    return [
        (lang.lower(), name.strip())
        for lang, name in re.findall(
            r"\[\[([a-zA-Z-]+):([^\[\]|\n]+)(?:\|[^\[\]\n]*)?\]\]", active_text(text)
        )
        if lang.lower() in langs and name.strip()
    ]


def _read_targets(langs, requests, known):
    batches = defaultdict(set)
    for lang, raw in requests:
        title = raw.partition("#")[0].strip()
        if lang not in langs or not title or re.search(r"[{}<>]", title):
            raise ValueError(f"无法静态解析候选：{lang}:{raw}")
        if (lang, title) not in known:
            batches[lang].add(title)
    for lang, batch in sorted(batches.items()):
        pages = read_pages(pwb.Site(lang, "re0"), sorted(batch), redirects=1)
        for title, p in pages.items():
            known[lang, title] = p


def inspect_interwiki(site):
    """对照直接声明与冲突候选，追溯外站声明；不把同页不同章节判成可互换。"""
    report = reports.ROOT + "interwiki"
    cases = conflicts(page_text(read_pages(site, [report])[report]))
    sources = read_pages(site, cases)
    langs = set(site.family.langs)
    direct = {
        t: declarations(page_text(p), langs - {site.code}) for t, p in sources.items()
    }
    requests = [pair for links in direct.values() for pair in links]
    for groups in cases.values():
        for lang, names in groups:
            requests.extend((lang, name) for name in names)
    known = {}
    _read_targets(langs, requests, known)

    def lookup(lang, raw):
        return known[lang, raw.partition("#")[0].strip()]

    def edges(lang, raw):
        page = lookup(lang, raw)
        return [] if "missing" in page else declarations(page_text(page), langs)

    # en 的分篇可能都指向外站合篇，冲突来自合篇的回链，而非 zh 的直接目标。
    via_en = {
        t: [pair for lang, raw in refs if lang == "en" for pair in edges(lang, raw)]
        for t, refs in direct.items()
    }
    _read_targets(langs, [pair for links in via_en.values() for pair in links], known)
    for t, groups in cases.items():
        print(t, sources[t]["revisions"][0]["revid"], "直链", len(direct[t]))
        for lang, name in direct[t]:
            p = lookup(lang, name)
            if "missing" in p or name != p["title"]:
                print(f"  {lang}:{name} →", "缺页" if "missing" in p else p["title"])
        for lang, names in groups:
            pageids = set()
            for name in names:
                p = lookup(lang, name)
                pageids.add(p.get("pageid"))
                print(f"  {lang}:{name} → {p['title']} id={p.get('pageid', '缺页')}")
            if len(pageids) == 1 and None not in pageids:
                print("  候选在同一页面，另核章节差异")
            choices = {n for code, n in direct[t] if code == lang}
            print(f"  zh → {lang}:", sorted(choices))
            for code, raw in sorted(set(direct[t] + via_en[t])):
                for dest, value in edges(code, raw):
                    if dest == lang and value not in choices:
                        print(f"  {code}:{raw} → {lang}:{value}")
