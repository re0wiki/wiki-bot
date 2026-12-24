"""src/tools/series_nav_audit.py 的纯函数测试（不触碰 wiki）。"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from repo_loader import load_module

sna = load_module("series_nav_audit", "src/tools/series_nav_audit.py")

EN_BOOK = """{{Re:Zero Light Novel Volumes
|Name = X
|Previous = [[Re:Zero Tanpenshuu Volume {prev}|Volume {prev}]]
|Next = {{next}}
}}"""


def IDENTITY(t):
    return t


def _pages(*pairs):
    return {t: {"en": en, "tabs": set()} for t, en in pairs}


# region subpage_root
def test_subpage_root_plain():
    assert sna.subpage_root("Re:Zero Tanpenshuu Volume 14/Synopsis") == (
        "Re:Zero Tanpenshuu Volume 14",
        "/Synopsis",
    )


def test_subpage_root_spaces_preserved_in_suffix():
    """词根查询要剥首尾空白；后缀保持原写法（与 zh 页 en 链接写法一致）。"""
    root, suffix = sna.subpage_root("The Dragon Nation / Story 1")
    assert root == "The Dragon Nation"
    assert suffix == "/ Story 1"


def test_subpage_root_multi_level():
    root, suffix = sna.subpage_root("A/B/C")
    assert root == "A" and suffix == "/B/C"


# region _prevnext_pairs
def test_prevnext_pairs_basic():
    pairs = sna._prevnext_pairs(EN_BOOK.format(prev=13, next=""))
    assert pairs == [("previous", "Re:Zero Tanpenshuu Volume 13")]


def test_prevnext_pairs_skip_nonlink_value():
    assert sna._prevnext_pairs("| next = }}") == []
    assert sna._prevnext_pairs("| previous = TBA") == []


# region iter_prevnext
def test_iter_main_page_plain():
    pages = _pages(("小说:短篇集第13卷", "Re:Zero Tanpenshuu Volume 13"))
    en_content = {"Re:Zero Tanpenshuu Volume 13": EN_BOOK.format(prev=12, next="")}
    out = list(sna.iter_prevnext(pages, en_content, IDENTITY))
    assert out == [("小说:短篇集第13卷", "previous", "Re:Zero Tanpenshuu Volume 12")]


def test_iter_subpage_derives_from_root():
    """梗概子页：自身 en 页无 prev/next → 取根页，目标加 /Synopsis。"""
    pages = _pages(
        ("小说:短篇集第14卷/梗概", "Re:Zero Tanpenshuu Volume 14/Synopsis"),
        ("小说:短篇集第14卷", "Re:Zero Tanpenshuu Volume 14"),
    )
    en_content = {
        "Re:Zero Tanpenshuu Volume 14/Synopsis": "==故事==\n正文",
        "Re:Zero Tanpenshuu Volume 14": EN_BOOK.format(prev=13, next=""),
    }
    out = list(sna.iter_prevnext(pages, en_content, IDENTITY))
    assert (
        "小说:短篇集第14卷/梗概",
        "previous",
        "Re:Zero Tanpenshuu Volume 13/Synopsis",
    ) in out
    assert ("小说:短篇集第14卷", "previous", "Re:Zero Tanpenshuu Volume 13") in out


def test_iter_subpage_own_chain_wins():
    """合集故事子页自身带 prev/next（故事链）时不从根页派生。"""
    pages = _pages(("小说:亲竜之国/故事①", "The Dragon Nation / Story 1"))
    en_content = {
        "The Dragon Nation / Story 1": "| next = [[The Dragon Nation / Story 2]]}}",
        "The Dragon Nation": "| next = [[The Dragon Nation / Story 0]]}}",
    }
    out = list(sna.iter_prevnext(pages, en_content, IDENTITY))
    assert out == [("小说:亲竜之国/故事①", "next", "The Dragon Nation / Story 2")]


def test_iter_subpage_own_en_missing_derives():
    """自身 en 页不存在（红链）时同样从根页派生。"""
    pages = _pages(("小说:短篇集第14卷/梗概", "Re:Zero Tanpenshuu Volume 14/Synopsis"))
    en_content = {"Re:Zero Tanpenshuu Volume 14": EN_BOOK.format(prev=13, next="")}
    out = list(sna.iter_prevnext(pages, en_content, IDENTITY))
    assert out == [
        (
            "小说:短篇集第14卷/梗概",
            "previous",
            "Re:Zero Tanpenshuu Volume 13/Synopsis",
        )
    ]


def test_iter_subpage_en_link_not_subpage_unaffected():
    """zh 子页但 en 链接不是子页：维持原样直取，不派生。"""
    pages = _pages(("术语:X/图库", "X"))
    en_content = {"X": EN_BOOK.format(prev=1, next="")}
    out = list(sna.iter_prevnext(pages, en_content, IDENTITY))
    assert out == [("术语:X/图库", "previous", "Re:Zero Tanpenshuu Volume 1")]


def test_iter_root_without_prevnext_no_checks():
    """根页无 prev/next（角色/游戏）→ 子页不产生检查项。"""
    pages = _pages(("角色:某/梗概", "Some Character/Synopsis"))
    en_content = {
        "Some Character/Synopsis": "正文",
        "Some Character": "{{Character}}",
    }
    assert list(sna.iter_prevnext(pages, en_content, IDENTITY)) == []


def test_iter_no_en_link_skipped():
    pages = _pages(("小说:原创页/梗概", ""))
    assert list(sna.iter_prevnext(pages, {}, IDENTITY)) == []


# region link_sets / self_entry_missing
def test_link_sets_live_excludes_comments():
    """活链接集剥除注释（占位暂存条目不算列出）；全量集含注释。"""
    src = (
        "{{Tab\n|[[小说:1卷|1]]\n<!--|[[小说:2卷|2]]-->\n<!-- 说明 [[小说:3卷]] -->\n}}"
    )
    all_links, live = sna.link_sets(src)
    assert all_links == {"小说:1卷", "小说:2卷", "小说:3卷"}
    assert live == {"小说:1卷"}


def test_self_entry_missing():
    pages = {
        "小说:1卷": {"en": "", "tabs": {"LN"}},
        "小说:2卷": {"en": "", "tabs": {"LN"}},
        "小说:3卷": {"en": "", "tabs": set()},  # 未挂 Tab 不参与
    }
    live = {"LN": {"小说:1卷"}}
    assert sna.self_entry_missing(pages, live) == ["小说:2卷"]
    assert sna.self_entry_missing(pages, live, {"小说:2卷"}) == []


class FakeSite:
    """MW fv2 simple_request + allpages 替身，供真实 query_pages/read_namespace 走通。"""

    def __init__(self, store, redirs=None, page_titles=None, broken_content=()):
        self.store = dict(store)
        self.redirs = dict(redirs or {})
        self.page_titles = list(page_titles) if page_titles is not None else list(store)
        self.broken_content = set(broken_content)
        self.allpages_calls = []

    def allpages(self, namespace=0, **kwargs):
        assert namespace == 0
        assert kwargs.get("filterredir") is False
        self.allpages_calls.append(kwargs.get("prefix", ""))
        prefix = kwargs.get("prefix") or ""
        return [
            SimpleNamespace(title=lambda t=t: t)
            for t in self.page_titles
            if t.startswith(prefix)
        ]

    def simple_request(self, **kwargs):
        assert kwargs["action"] == "query"
        params = dict(kwargs)
        requested = params["titles"].split("|")
        prop = params.get("prop", "")
        pages, normalized, redirects = [], [], []
        seen_final = set()
        for req in requested:
            cur = sna.norm(req)
            if cur != req:
                normalized.append({"from": req, "to": cur})
            while cur in self.redirs:
                nxt = self.redirs[cur]
                redirects.append({"from": cur, "to": nxt})
                cur = nxt
            if cur in seen_final:
                continue  # MW 对解析到同一终态页的多个请求只返回一条 page
            seen_final.add(cur)
            if cur not in self.store:
                pages.append({"title": cur, "missing": True})
                continue
            pg = {"title": cur}
            if "revisions" in prop.split("|"):
                if cur in self.broken_content:
                    pg["revisions"] = []
                else:
                    pg["revisions"] = [
                        {
                            "revid": 1,
                            "slots": {"main": {"content": self.store[cur]}},
                        }
                    ]
            pages.append(pg)
        query = {"pages": pages}
        if normalized:
            query["normalized"] = normalized
        if redirects:
            query["redirects"] = redirects
        return SimpleNamespace(submit=lambda: {"query": query})


def test_prevnext_pairs_exclude_navbox_comment_nowiki():
    content = (
        "{{Infobox book\n"
        "<!--| previous = [[Comment Prev]]-->\n"
        "<!--\n| next = [[Comment Next]]\n-->\n"
        "<nowiki>| previous = [[Nowiki Prev]]</nowiki>\n"
        "<pre>\n| next = [[Pre Next]]\n</pre>\n"
        "| previous = [[Real Prev|显示]]\n"
        "| next = [[Real Next]]\n"
        "}}\n"
        "{{Navbox\n| previous = [[Nav Prev]]\n| next = [[Nav Next]]\n}}\n"
        "{{Light Novel Navigation|next = [[LN Nav Next]]}}\n"
        "{{Series Navbox|previous = [[S Prev]]}}\n"
        "{{Quote|previous = [[Q Prev]]}}\n"
    )
    assert sna._prevnext_pairs(content) == [
        ("previous", "Real Prev"),
        ("next", "Real Next"),
    ]


def test_prevnext_pairs_direct_only_inline_and_nested_template_value():
    content = (
        "{{Infobox book|previous = [[Inline Prev]]|next = {{Foo|previous = [[Inner P]]}}|"
        "other = {{Inner\n| next = [[Nested Next]]\n}}}}\n"
        "{{Other\n| previous = [[Outside Prev]]\n}}"
    )
    assert sna._prevnext_pairs(content) == [("previous", "Inline Prev")]


def test_prevnext_pairs_bare_fragment_supported():
    assert sna._prevnext_pairs("| previous = [[A]]\n| next = [[B]]\n") == [
        ("previous", "A"),
        ("next", "B"),
    ]


def test_prevnext_pairs_infobox_name_variants():
    content = (
        "{{Anime Infobox\n| previous = [[E1]]\n}}\n"
        "{{Re:Zero Anime\n| next = [[E3]]\n}}\n"
        "{{Navbox Infobox\n| next = [[N1]]\n}}"
    )
    assert sna._prevnext_pairs(content) == [("previous", "E1"), ("next", "E3")]


def test_link_sets_nowiki_excluded_comment_placeholder_kept_in_all():
    src = (
        "{{Tab\n|[[小说:1卷|1]]\n"
        "<!--|[[小说:2卷|2]]-->\n"
        "<nowiki>[[小说:99卷]]</nowiki>\n"
        "<syntaxhighlight>[[小说:98卷]]</syntaxhighlight>\n}}"
    )
    all_links, live = sna.link_sets(src)
    assert all_links == {"小说:1卷", "小说:2卷"}
    assert live == {"小说:1卷"}


def test_batch_query_multihop_redirect_final_and_missing_and_content_error():
    site = FakeSite(
        {"Final Vol": "BODY", "Mid Vol": "MID"},
        redirs={"Old Vol": "Mid Vol", "Mid Vol": "Final Vol"},
    )
    contents, redirs, missing = sna.batch_query(
        site, ["Old_Vol", "Final Vol", "Gone Vol"]
    )
    assert contents["Final Vol"] == "BODY"
    assert contents["Old Vol"] == "BODY"
    assert redirs["Old Vol"] == "Final Vol"  # 一步直达终态，非中间跳
    assert "Gone Vol" in missing and "Gone Vol" not in contents

    broken = FakeSite({"Bad Page": "x"}, broken_content={"Bad Page"})
    with pytest.raises(ValueError):
        sna.batch_query(broken, ["Bad Page"])

    def fake_query_pages(site_arg, titles, **params):
        return {t: {"title": sna.norm(t)} for t in titles}

    orig = sna.query_pages
    sna.query_pages = fake_query_pages
    try:
        with pytest.raises(ValueError):
            sna.batch_query(site, ["X"])
    finally:
        sna.query_pages = orig


def test_scan_zh_active_en_title_and_tabs_ignore_disabled():
    text = (
        "<!-- [[en:Wrong En]] {{Tab/Fake}} -->\n"
        "<nowiki>[[en:Nowiki En]] {{Tab/Nowiki}}</nowiki>\n"
        "{{Init}}\n"
        "{{Tab/Real LN}}\n"
        "正文 [[en:Real En#Section|label]]\n"
    )
    site = FakeSite({"小说:1卷": text})
    pages, en2zh, _ = sna.scan_zh(site)
    assert pages["小说:1卷"]["en"] == "Real En"
    assert pages["小说:1卷"]["tabs"] == {"Real LN"}
    assert en2zh == {"Real En": "小说:1卷"}


def test_collect_checks_ordinary_en_redlink_and_multihop_target():
    pages = {
        "小说:第0卷": {"en": "Vol 0", "tabs": set()},
        "小说:第1卷": {"en": "Vol 1", "tabs": set()},
    }
    en2zh = {i["en"]: t for t, i in pages.items()}
    infobox = (
        "{{Re:Zero Light Novel Volumes\n"
        "|Previous = [[Old_Vol_0]]\n"
        "|Next = [[Vol 3]]\n"
        "}}"
    )
    site = FakeSite(
        {"Vol 0": "正文", "Vol 1": infobox, "Mid Vol 0": "mid"},
        redirs={"Old Vol 0": "Mid Vol 0", "Mid Vol 0": "Vol 0"},
    )
    checks = sna.collect_checks(site, pages, en2zh)
    by_dir = {c["direction"]: c for c in checks}
    assert by_dir["previous"]["zh_target"] == "小说:第0卷"
    assert not by_dir["previous"]["en_redlink"]
    assert by_dir["next"]["en_redlink"] is True

    covered, layered, na, uncovered = sna.classify_checks(pages, checks, {})
    assert not covered and not layered
    # previous 目标解析为现存 zh 页且页面无 Tab，属正常未覆盖；next 是 en 红链归 N/A
    assert len(uncovered) == 1 and uncovered[0][0]["direction"] == "previous"
    na_reasons = {c["direction"]: reason for c, reason in na}
    assert na_reasons.get("next") == "en 红链"


def test_collect_checks_derived_subpage_en_redlink():
    pages = {"小说:1卷/梗概": {"en": "Vol 1/Synopsis", "tabs": set()}}
    en2zh = {"Vol 1/Synopsis": "小说:1卷/梗概"}
    site = FakeSite(
        {
            "Vol 1": "{{Infobox book\n|next = [[Vol 2]]\n}}",
            "Vol 2": "正文",
        }
    )
    checks = sna.collect_checks(site, pages, en2zh)
    assert len(checks) == 1 and checks[0]["en_target"] == "Vol 2/Synopsis"
    assert checks[0]["en_redlink"] is True
    _, _, na, uncovered = sna.classify_checks(pages, checks, {})
    assert not uncovered
    assert len(na) == 1 and na[0][1] == "en 红链"


def test_collect_checks_en_redirect_to_missing_is_redlink():
    pages = {"小说:第1卷": {"en": "Vol 1", "tabs": set()}}
    en2zh = {"Vol 1": "小说:第1卷"}
    site = FakeSite(
        {"Vol 1": "{{Infobox book\n|next = [[Old Gone]]\n}}"},
        redirs={"Old Gone": "Gone Target"},
    )
    checks = sna.collect_checks(site, pages, en2zh)
    assert len(checks) == 1
    assert checks[0]["en_redlink"] is True
    _, _, na, uncovered = sna.classify_checks(pages, checks, {})
    assert not uncovered and len(na) == 1 and na[0][1] == "en 红链"


def test_split_different_part_bases_not_same_group():
    zh_en = {"X前篇": "Work A Part 1", "X后篇": "Work B Part 2"}
    members = {"前篇": "X前篇", "后篇": "X后篇"}
    problems = sna.group_problems(
        "X", members, "Work A", {"Work A Part 1", "Work A Part 2"}, zh_en
    )
    assert problems  # 不同原作的 Part 不能混成同组

    # 正常同原作 3 篇拆分不误伤
    ok_en = {"前": "Work Part 1", "中": "Work Part 2", "后": "Work Part 3"}
    ok_members = {"前篇": "前", "中篇": "中", "后篇": "后"}
    assert (
        sna.group_problems(
            "W",
            ok_members,
            "Work",
            {"Work Part 1", "Work Part 2", "Work Part 3"},
            ok_en,
        )
        == []
    )


def test_check_splits_cross_work_and_duplicate_part_mismatch():
    store = {"Work A Part 1": "a1", "Work A Part 2": "a2"}
    site = FakeSite(store)
    pages = {
        "X前篇": {"en": "Work A Part 1", "tabs": set()},
        "X后篇": {"en": "Work B Part 2", "tabs": set()},
    }
    sg = {"X": {"前篇": "X前篇", "后篇": "X后篇"}}
    mismatches, n_groups = sna.check_splits(site, pages, sg)
    assert n_groups == 1 and len(mismatches) == 1

    # 后缀写法不同但都指同一 Part，不能因数量凑对而判正常
    pages2 = {
        "Y前篇": {"en": "Work A Part 1", "tabs": set()},
        "Y（前篇）": {"en": "Work A Part 1", "tabs": set()},
    }
    sg2 = {"Y": {"前篇": "Y前篇", "（前篇）": "Y（前篇）"}}
    mismatches2, _ = sna.check_splits(site, pages2, sg2)
    assert len(mismatches2) == 1


def test_tab_call_template_and_chinese_namespace_forms():
    texts = {
        "小说:A": "{{Init}}\n{{Tab/LN}}\n正文",
        "小说:B": "{{Init}}\n{{Template:Tab/LN}}\n正文",
        "小说:C": "{{Init}}\n{{模板:Tab/LN}}\n{{ template : Tab/Anime S1 |x=1}}\n",
        "小说:D": "<!-- {{Tab/Fake}} -->\n{{模板:Tab/Real}}\n<nowiki>{{Template:Tab/No}}</nowiki>",
    }
    site = FakeSite(texts)
    pages, _, _ = sna.scan_zh(site)
    assert pages["小说:A"]["tabs"] == {"LN"}
    assert pages["小说:B"]["tabs"] == {"LN"}
    assert pages["小说:C"]["tabs"] == {"LN", "Anime S1"}
    assert pages["小说:D"]["tabs"] == {"Real"}
    for form in ("LN", "Tab/LN", "Template:Tab/LN", "模板:Tab/LN"):
        assert sna.tab_template_title(form) == "Template:Tab/LN"


def test_check_splits_parts_above_4_and_redirect_gaps():
    # Part 3、4 已合并重定向（序号有空洞），en 现存独立 Part 页为 1、2、6
    store = {
        "Work Part 1": "p1",
        "Work Part 2": "p2",
        "Work Part 6": "p6",
    }
    redirs = {"Work Part 3": "Work Part 2", "Work Part 4": "Work Part 6"}
    site = FakeSite(store, redirs=redirs, page_titles=[*store, *redirs])
    pages = {
        "W前篇": {"en": "Work Part 1", "tabs": set()},
        "W中篇": {"en": "Work Part 2", "tabs": set()},
        "W后篇": {"en": "Work Part 6", "tabs": set()},
    }
    sg = {"W": {"前篇": "W前篇", "中篇": "W中篇", "后篇": "W后篇"}}
    mismatches, n_groups = sna.check_splits(site, pages, sg)
    assert n_groups == 1 and mismatches == []
    # 走前缀枚举而非全空间扫描，也不硬编码只查 Part 1..4
    assert site.allpages_calls and all(
        p.startswith("Work Part") for p in site.allpages_calls
    )


def test_check_splits_counts_five_parts_not_capped_at_four():
    store = {f"Five Part {i}": "x" for i in range(1, 6)}
    site = FakeSite(store)
    pages = {
        "F前篇": {"en": "Five Part 1", "tabs": set()},
        "F后篇": {"en": "Five Part 5", "tabs": set()},
    }
    sg = {"F": {"前篇": "F前篇", "后篇": "F后篇"}}
    mismatches, _ = sna.check_splits(site, pages, sg)
    assert mismatches and any("en 拆 5 篇" in p for _, ps in mismatches for p in ps)
