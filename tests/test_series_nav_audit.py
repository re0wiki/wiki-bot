"""src/tools/series_nav_audit.py 的纯函数测试（不触碰 wiki）。"""

import re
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
    """词根查询剥首尾空白；后缀保留原始后缀（含 / 前空格），拼接目标后不丢空格。"""
    root, suffix = sna.subpage_root("The Dragon Nation / Story 1")
    assert root == "The Dragon Nation"
    assert suffix == " / Story 1"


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
    """活链接集只含可转置活链接；全量集含活链接与严格整行占位，不含普通说明注释。"""
    src = (
        "{{Tab\n|[[小说:1卷|1]]\n<!--|[[小说:2卷|2]]-->\n<!-- 说明 [[小说:3卷]] -->\n}}"
    )
    all_links, live = sna.link_sets(src)
    assert all_links == {"小说:1卷", "小说:2卷"}
    assert live == {"小说:1卷"}


def test_link_sets_noinclude_and_strict_placeholder_semantics():
    src = (
        "{{Tab\n"
        "|[[小说:1卷|1]]\n"
        "<!--|[[小说:2卷|2]]-->\n"
        "<!--暂未搬运--><!--|[[小说:4卷|4]]-->\n"
        "<!-- 说明 [[小说:3卷]] -->\n"
        "<noinclude>[[小说:90卷]]</noinclude>\n"
        "<noinclude><!--|[[小说:91卷|91]]--></noinclude>\n"
        "<noinclude/>\n"
        "}}\n"
    )
    all_links, live = sna.link_sets(src)
    assert live == {"小说:1卷"}
    assert all_links == {"小说:1卷", "小说:2卷", "小说:4卷"}


def test_link_sets_includeonly_and_onlyinclude_scope():
    # 无 onlyinclude 时 includeonly 内链接/占位都会转置到引用页
    src_inc = (
        "<includeonly>{{Tab\n|[[小说:1卷|1]]\n<!--|[[小说:2卷|2]]-->\n}}</includeonly>\n"
        "<noinclude>[[小说:90卷]]</noinclude>"
    )
    assert sna.link_sets(src_inc) == (
        {"小说:1卷", "小说:2卷"},
        {"小说:1卷"},
    )
    # 有 onlyinclude 时只有 onlyinclude 体内会转置；注释里的假 onlyinclude 不构成限制
    src_only = (
        "<onlyinclude><includeonly>{{Tab\n|[[小说:1卷|1]]\n"
        "<!--|[[小说:2卷|2]]-->\n}}</includeonly></onlyinclude>\n"
        "{{Tab\n|[[小说:95卷|95]]\n<!--|[[小说:96卷|96]]-->\n}}\n"
        "<noinclude><!-- <onlyinclude> -->[[小说:90卷]]</noinclude>\n"
    )
    assert sna.link_sets(src_only) == (
        {"小说:1卷", "小说:2卷"},
        {"小说:1卷"},
    )
    fake_tag = "<!-- <onlyinclude> -->{{Tab\n|[[小说:1卷|1]]\n}}\n<onlyinclude/>"
    assert sna.link_sets(fake_tag) == ({"小说:1卷"}, {"小说:1卷"})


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


@pytest.mark.parametrize(
    "sep,expected_target",
    [
        ("/", "The Dragon Nation 2/Story 1"),
        (" / ", "The Dragon Nation 2 / Story 1"),
    ],
)
def test_collect_checks_subpage_root_space_suffix_finds_existing_neighbor(
    sep, expected_target
):
    """子页自身无 prev/next 从根页派生：根页查询去空白，后缀保留原始空白再拼目标。"""
    e1 = f"The Dragon Nation{sep}Story 1"
    e2 = f"The Dragon Nation 2{sep}Story 1"
    zh1, zh2 = "小说:国家/故事①", "小说:国家2/故事①"
    en = FakeSite(
        {
            e1: "正文",
            e2: "正文",
            "The Dragon Nation": "{{Infobox book|next = [[The Dragon Nation 2]]}}",
            "The Dragon Nation 2": "正文",
        }
    )
    pages = {
        zh1: {"en": sna.norm(e1), "tabs": set()},
        zh2: {"en": sna.norm(e2), "tabs": set()},
    }
    en2zh = {sna.norm(e1): zh1, sna.norm(e2): zh2}
    checks = sna.collect_checks(en, pages, en2zh)
    assert len(checks) == 1
    c = checks[0]
    assert c["en_target"] == expected_target
    assert c["zh_target"] == zh2 and c["en_redlink"] is False
    _, _, na, uncovered = sna.classify_checks(pages, checks, {})
    assert na == []
    assert len(uncovered) == 1 and uncovered[0][0]["zh_target"] == zh2
    all_l, _ = sna.link_sets(f"{{{{Tab\n|[[{zh2}|2]]\n}}}}")
    pages[zh1]["tabs"] = {"X"}
    covered, _, na2, uncovered2 = sna.classify_checks(pages, checks, {"X": all_l})
    assert len(covered) == 1 and not na2 and not uncovered2


def test_collect_checks_preserves_final_titles_for_redirect_aliases():
    """来源与目标的 en 链接均可能是重定向前别名：分别保留已解析终态，缺页不留伪终态。"""
    pages = {
        "小说:44卷": {"en": "Old Vol 44", "tabs": {"LN"}},
        "小说:45卷": {"en": "Vol 45", "tabs": {"LN"}},
        "小说:丢失卷": {"en": "Gone Vol", "tabs": set()},
    }
    en2zh = {i["en"]: t for t, i in pages.items()}
    site = FakeSite(
        {
            "Vol 44": "正文",
            "Vol 45": "{{Infobox book|previous = [[Old Vol 44]]|next = [[Gone Vol]]}}",
        },
        redirs={
            "Old Vol 44": "Mid Vol 44",
            "Mid Vol 44": "Vol 44",
            "Gone Vol": "Gone End",
        },
    )
    checks = sna.collect_checks(site, pages, en2zh)
    by_dir = {c["direction"]: c for c in checks}
    assert by_dir["previous"]["en_target"] == "Old Vol 44"
    assert by_dir["previous"]["en_target_final"] == "Vol 44"
    assert by_dir["previous"]["en_source_final"] == "Vol 45"
    assert by_dir["next"]["en_redlink"] is True
    assert by_dir["next"]["en_target_final"] is None
    assert pages["小说:44卷"]["en_final"] == "Vol 44"
    assert pages["小说:丢失卷"]["en_final"] is None

    # 不在首批查询集内的额外目标经 _resolve_extra_targets 补查后同样写入终态
    pages2 = {"小说:50卷": {"en": "Vol 50", "tabs": set()}}
    site2 = FakeSite(
        {
            "Vol 50": "{{Infobox book|next = [[Extra Alias]]}}",
            "Extra Final": "正文",
        },
        redirs={"Extra Alias": "Extra Final"},
    )
    (c2,) = sna.collect_checks(site2, pages2, {"Vol 50": "小说:50卷"})
    assert c2["en_target"] == "Extra Alias" and c2["en_target_final"] == "Extra Final"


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


def test_classify_coverage_placeholder_vs_noinclude_and_note():
    pages = {
        "小说:44卷": {"en": "Vol 44", "tabs": {"LN"}},
        "小说:45卷": {"en": "Vol 45", "tabs": {"LN"}},
    }
    checks = [
        {
            "zh_page": "小说:44卷",
            "direction": "next",
            "en_target": "Vol 45",
            "zh_target": "小说:45卷",
            "en_redlink": False,
        }
    ]
    # 合法整行占位计入覆盖，但不算活链接（自身条目仍需补齐/激活）
    ph = "{{Tab\n|[[小说:44卷|44]]\n<!--|[[小说:45卷|45]]-->\n}}"
    all_l, live_l = sna.link_sets(ph)
    covered, _, _, uncovered = sna.classify_checks(pages, checks, {"LN": all_l})
    assert len(covered) == 1 and not uncovered and live_l == {"小说:44卷"}
    assert sna.self_entry_missing(pages, {"LN": live_l}) == ["小说:45卷"]

    for hidden in (
        "{{Tab\n|[[小说:44卷|44]]\n}}\n<noinclude>[[小说:45卷]]</noinclude>",
        "{{Tab\n|[[小说:44卷|44]]\n<noinclude><!--|[[小说:45卷|45]]--></noinclude>\n}}",
        "{{Tab\n|[[小说:44卷|44]]\n}}\n<!-- 说明 [[小说:45卷]] -->",
    ):
        all_l, live_l = sna.link_sets(hidden)
        _, _, _, uncovered = sna.classify_checks(pages, checks, {"LN": all_l})
        assert (
            len(uncovered) == 1 and uncovered[0][1] == "目标不在 Tab 链接集（含两跳）"
        )
        assert sna.self_entry_missing(pages, {"LN": live_l}) == ["小说:45卷"]


class _TsFakePage:
    def __init__(self, wiki, title):
        self._wiki = wiki
        self._title = title
        self.text = wiki["texts"].get(title, "")
        self.latest_revision = SimpleNamespace(revid=41)

    def exists(self):
        return self._title in self._wiki["texts"]

    def save(self, summary="", bot=True, **kwargs):
        if self._title == "User:IchiSanNi/tab_sync":
            assert kwargs.pop("apply_cosmetic_changes") is False
        if self.exists():
            assert kwargs == {"baserevid": 41, "nocreate": True}
        else:
            assert kwargs == {"createonly": True}
        self._wiki["saves"].append((self._title, self.text))
        self._wiki["texts"][self._title] = self.text


def _setup_ts_fake(monkeypatch, zh_texts, en_texts, redirs=None):
    ts = load_module("re0_tab_sync", "src/scripts/re0_tab_sync.py")
    main_titles = [
        t
        for t in zh_texts
        if not t.startswith(("Template:", "User:", "Category:", "File:"))
    ]
    zh_site = FakeSite(zh_texts, redirs=redirs, page_titles=main_titles)
    # zh_site.store 是拷贝，写入直接落到 store 才能让后续查询读到最新文本
    wiki = {"texts": zh_site.store, "saves": []}
    en_site = FakeSite(en_texts, page_titles=list(en_texts))
    fake_pwb = SimpleNamespace(
        Page=lambda s, title: _TsFakePage(wiki, title),
        Site=lambda lang=None, *a, **k: en_site if lang == "en" else zh_site,
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
    )
    monkeypatch.setattr(ts, "script_args", lambda: False)
    monkeypatch.setattr(ts, "zh_site", lambda: zh_site)
    monkeypatch.setattr(ts, "pwb", fake_pwb)
    monkeypatch.setattr(ts, "config", SimpleNamespace(simulate=False))
    monkeypatch.setattr(ts.reports, "pwb", fake_pwb)
    monkeypatch.setattr(ts.reports, "config", ts.config)
    monkeypatch.setattr(ts.reports, "check_zh_site", lambda *a, **kw: None)
    return ts, wiki


@pytest.mark.parametrize(
    "tab_src,hidden_piece",
    [
        (
            "{{Tab\n|[[小说:44卷|44]]\n}}\n<noinclude>[[小说:45卷]]</noinclude>",
            "<noinclude>[[小说:45卷]]</noinclude>",
        ),
        (
            "{{Tab\n|[[小说:44卷|44]]\n<noinclude>[[小说:45卷]]</noinclude>\n}}",
            "<noinclude>[[小说:45卷]]</noinclude>",
        ),
        (
            "{{Tab\n|[[小说:44卷|44]]\n}}\n<noinclude><!--|[[小说:45卷|45]]--></noinclude>",
            "<noinclude><!--|[[小说:45卷|45]]--></noinclude>",
        ),
        (
            "{{Tab\n|[[小说:44卷|44]]\n}}\n<!-- 说明 [[小说:45卷]] -->",
            "<!-- 说明 [[小说:45卷]] -->",
        ),
    ],
)
def test_e2e_invisible_only_target_becomes_live_and_second_run_zero_saves(
    monkeypatch, tab_src, hidden_piece
):
    zh_texts = {
        "小说:44卷": "{{Init}}\n{{Tab/LN}}\n[[en:Vol 44]]\n正文",
        "小说:45卷": "{{Init}}\n{{Tab/LN}}\n[[en:Vol 45]]\n正文",
        "Template:Tab/LN": tab_src,
    }
    en_texts = {
        "Vol 44": "{{Infobox book\n|next = [[Vol 45]]\n}}",
        "Vol 45": "{{Infobox book\n|previous = [[Vol 44]]\n}}",
    }
    ts, wiki = _setup_ts_fake(monkeypatch, zh_texts, en_texts)
    ts.main()

    saved = wiki["texts"]["Template:Tab/LN"]
    # 跨模块一致：审计 link_sets 与 tab_sync 写入结果都认为 45 已是可转置活链接
    assert "小说:45卷" in sna.link_sets(saved)[1]
    assert "小说:45卷" in ts.link_sets(saved)[1]
    assert hidden_piece in saved  # 隐藏区/说明注释本身未被激活或篡改
    outside_noinclude = re.sub(
        r"<noinclude>.*?</noinclude>", "", saved, flags=re.DOTALL
    )
    assert "|[[小说:45卷|45]]" in outside_noinclude
    assert not sna.self_entry_missing(
        {"小说:44卷": {"tabs": {"LN"}}, "小说:45卷": {"tabs": {"LN"}}},
        {"LN": sna.link_sets(saved)[1]},
    )
    report = wiki["texts"][ts.REPORT_PAGE]
    assert "=== 未覆盖与未写入遗留 ===\n（无）" in report

    wiki["saves"].clear()
    ts.main()
    assert wiki["saves"] == []


def test_e2e_note_comment_inside_block_reported_not_silently_covered(monkeypatch):
    tab_src = "{{Tab\n|[[小说:44卷|44]]\n<!-- 说明 [[小说:45卷]] -->\n}}"
    zh_texts = {
        "小说:44卷": "{{Init}}\n{{Tab/LN}}\n[[en:Vol 44]]\n正文",
        "小说:45卷": "{{Init}}\n{{Tab/LN}}\n[[en:Vol 45]]\n正文",
        "Template:Tab/LN": tab_src,
    }
    en_texts = {
        "Vol 44": "{{Infobox book\n|next = [[Vol 45]]\n}}",
        "Vol 45": "{{Infobox book\n|previous = [[Vol 44]]\n}}",
    }
    ts, wiki = _setup_ts_fake(monkeypatch, zh_texts, en_texts)
    ts.main()
    # 块内含说明注释：机械插入保守拒绝，但不得冒充已覆盖/已修好
    assert wiki["texts"]["Template:Tab/LN"] == tab_src
    report = wiki["texts"][ts.REPORT_PAGE]
    assert (
        "小说:45卷" in report and "（无）" not in report.split("== 拆分对应失配 ==")[0]
    )
    assert sna.self_entry_missing(
        {"小说:45卷": {"tabs": {"LN"}}}, {"LN": sna.link_sets(tab_src)[1]}
    ) == ["小说:45卷"]

    # 报告已稳定、模板零写入：第二次运行完全不写（含报告页）
    wiki["saves"].clear()
    ts.main()
    assert wiki["saves"] == []


def test_e2e_onlyinclude_activation_and_noinclude_placeholder_kept(monkeypatch):
    tab_src = (
        "<onlyinclude>{{Tab\n|[[小说:44卷|44]]\n<!--|[[小说:45卷|45]]-->\n}}</onlyinclude>\n"
        "<noinclude><!--|[[小说:46卷|46]]-->[[Category:分页模板]]</noinclude>\n"
        "{{Tab\n<!--|[[小说:47卷|47]]-->\n}}"
    )
    zh_texts = {
        "小说:44卷": "{{Init}}\n{{Tab/LN}}\n正文",
        "小说:45卷": "正文",
        "小说:46卷": "正文",
        "小说:47卷": "正文",
        "Template:Tab/LN": tab_src,
    }
    ts, wiki = _setup_ts_fake(monkeypatch, zh_texts, {})
    ts.main()
    saved = wiki["texts"]["Template:Tab/LN"]
    only_part = saved.split("</onlyinclude>")[0]
    assert "|[[小说:45卷|45]]" in only_part and "<!--|[[小说:45卷" not in only_part
    assert "<noinclude><!--|[[小说:46卷|46]]-->" in saved
    assert "<!--|[[小说:47卷|47]]-->" in saved
    report = wiki["texts"][ts.REPORT_PAGE]
    assert "待激活占位目标" not in report
    assert "=== 未覆盖与未写入遗留 ===\n（无）" in report

    wiki["saves"].clear()
    ts.main()
    assert wiki["saves"] == []


def test_e2e_anchor_only_in_noinclude_never_inserts_into_noinclude(monkeypatch):
    tab_src = (
        "{{Tab\n|[[小说:43卷|43]]\n<noinclude>\n|[[小说:44卷|44]]\n</noinclude>\n}}\n"
    )
    zh_texts = {
        "小说:43卷": "正文",
        "小说:44卷": "{{Init}}\n{{Tab/LN}}\n[[en:Vol 44]]\n正文",
        "小说:45卷": "{{Init}}\n{{Tab/LN}}\n[[en:Vol 45]]\n正文",
        "Template:Tab/LN": tab_src,
    }
    en_texts = {
        "Vol 44": "{{Infobox book\n|next = [[Vol 45]]\n}}",
        "Vol 45": "{{Infobox book\n|previous = [[Vol 44]]\n}}",
    }
    ts, wiki = _setup_ts_fake(monkeypatch, zh_texts, en_texts)
    ts.main()
    # 锚 44 仅在 noinclude 内：模板不被写入，报告明确列出遗留
    assert wiki["texts"]["Template:Tab/LN"] == tab_src
    assert "小说:44卷" in wiki["texts"][ts.REPORT_PAGE]
    assert "小说:45卷" in wiki["texts"][ts.REPORT_PAGE]

    wiki["saves"].clear()
    ts.main()
    assert wiki["saves"] == []


def test_cross_module_placeholder_and_live_semantics_agree():
    ts = load_module("re0_tab_sync", "src/scripts/re0_tab_sync.py")
    src = (
        "<!-- 说明 [[小说:90卷]] 与假 <onlyinclude> -->\r\n"
        "{{Tab\r\n"
        "|[[小说:1卷|1]]\r\n"
        "<!--暂未搬运--><!--|[[小说:2卷|2]]-->\r\n"
        "<noinclude><!--|[[小说:3卷|3]]-->[[小说:4卷]]</noinclude>\r\n"
        "}}\r\n"
        "<includeonly><!--|[[小说:5卷|5]]--></includeonly>\r\n"
    )
    assert sna.link_sets(src) == ts.link_sets(src)
    all_l, live = sna.link_sets(src)
    assert live == {"小说:1卷"}
    assert all_l == {"小说:1卷", "小说:2卷", "小说:5卷"}
    sna_ph = [m.group(0) for m in sna.placeholder_matches(src)]
    ts_ph = [m.group(0) for m in ts._placeholder_matches(src)]
    assert sna_ph == ts_ph
    assert len(sna_ph) == 2  # 小说:2卷 与小说:5卷（小说:3卷 在 noinclude 内不算）
    out, activated = ts.activate_placeholders(
        src, {"小说:2卷": "小说:2卷", "小说:3卷": "小说:3卷", "小说:5卷": "小说:5卷"}
    )
    assert activated == ["小说:2卷", "小说:5卷"]
    bare_lf_free = "\n" not in out.replace("\r\n", "")
    assert out.count("\r\n") == src.count("\r\n") and bare_lf_free
    assert "<!--|[[小说:3卷|3]]-->" in out  # noinclude 内占位保持原样
    assert "小说:1卷" in sna.link_sets(out)[1] and "小说:2卷" in sna.link_sets(out)[1]
