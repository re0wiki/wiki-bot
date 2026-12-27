"""src/scripts/re0_category.py 的纯函数测试（不触碰 wiki）。"""

from unittest.mock import Mock

import pytest
from repo_loader import load_module

rc = load_module("re0_category", "src/scripts/re0_category.py")

MAPPING = {"Deceased": "已故角色", "Characters": "角色", "Emilia Camp": "爱蜜莉雅阵营"}
MANAGED = set(MAPPING) | set(MAPPING.values())
INIT_CATS = rc.parse_init_cats(
    "local prefixes = { '角色', '术语' }\nlocal suffixes = { '图库' }",
    "if x then\n  c = a\nelse\n  c = '杂项'\nend",
)


def sync(
    text,
    registered=frozenset(),
    en_cats=(),
    mapping=MAPPING,
    managed=MANAGED,
    excluded=frozenset(),
    init_cats=INIT_CATS,
):
    return rc.compute_sync(
        text, set(registered), list(en_cats), mapping, managed, excluded, init_cats
    )


# region CAT_LINE_RE
def test_cat_line_basic():
    assert [m.group(1) for m in rc.CAT_LINE_RE.finditer("[[Category:角色]]\n")] == [
        "角色"
    ]


def test_cat_line_localized_and_sortkey():
    text = "[[分类:角色]]\n[[分類:術語|*]]\n[[Category:X|排序键]]\n"
    names = [m.group(1) for m in rc.CAT_LINE_RE.finditer(text)]
    assert names == ["角色", "術語", "X"]


def test_cat_line_colon_inline_not_matched():
    """[[:Category:X]] 是内联链接不是归类。"""
    assert rc.CAT_LINE_RE.search("[[:Category:角色]]\n") is None


def test_cat_line_indented_not_matched():
    """行前空格是 preformatted 文本，不构成归类。"""
    assert rc.CAT_LINE_RE.search(" [[Category:角色]]\n") is None


def test_cat_line_mid_text_not_matched():
    assert rc.CAT_LINE_RE.search("正文[[Category:角色]]\n") is None


# endregion
# region parse_en_link
@pytest.mark.parametrize(
    "hidden", ["<!--{}-->", "<nowiki>{}</nowiki>", "<pre>{}</pre>"]
)
def test_ignore_disabled_declarations_and_converge(hidden):
    old = hidden.format("\n[[en:Old]]\n[[Category:Deceased]]\n")
    text = old + "\n[[EN:new_page#History|x]]\n"
    assert rc.parse_en_link(text) == "New page"
    revised = sync(text, en_cats=["Deceased"])[0]
    assert revised == old + "\n[[Category:已故角色]]\n[[EN:new_page#History|x]]\n"
    assert sync(revised, registered={"已故角色"}, en_cats=["Deceased"])[0] is None
    dead = hidden.format("[[Category:自动清空分类]][[en:Category:Deceased]]")
    assert not rc.find_autoempty({"Deceased": dead})
    assert not rc.build_mapping({"已故角色": dead})[0]


@pytest.mark.parametrize(
    "text",
    [
        "[[Category:Deceased]]另见[[Other]]",
        "[[Category:Deceased]]<!--保留-->",
        "{{#if:1|\n[[Category:Deceased]]\n}}",
    ],
)
def test_only_manage_standalone_category_lines(text):
    assert sync(text)[0] is None


def test_parse_en_link_first():
    assert (
        rc.parse_en_link("正文\n[[en:Natsuki Subaru]]\n[[en:Other]]")
        == "Natsuki Subaru"
    )


def test_parse_en_link_normalizes():
    assert rc.parse_en_link("[[en:natsuki_subaru#Life|昴]]") == "Natsuki subaru"


def test_parse_en_link_none():
    assert rc.parse_en_link("没有链接") is None
    assert rc.parse_en_link("[[en:]]") is None  # 首页空目标特例


# endregion
# region build_mapping
def test_build_mapping_basic():
    mapping, conflicts, hints, _ = rc.build_mapping(
        {"角色": "[[en:Category:Characters]]"}
    )
    assert mapping == {"Characters": "角色"}
    assert conflicts == []
    assert any("[[:Category:Characters]] 待建" in h for h in hints)


def test_build_mapping_redirect_crosscheck_ok():
    mapping, conflicts, _, _ = rc.build_mapping(
        {
            "角色": "[[en:Category:Characters]]",
            "Characters": "{{Category redirect|角色}}",
        }
    )
    assert mapping == {"Characters": "角色"}
    assert conflicts == []


def test_same_name_mapping_is_a_category_not_a_missing_redirect():
    assert rc.build_mapping({"Elf": "[[en:Category:Elf]]"}) == (
        {"Elf": "Elf"},
        [],
        [],
        set(),
    )


def test_count_distinct_final_sources_not_claims():
    a = {"title": "A", "categories": [{"title": "Category:New"}]}
    pages = {"Old": a, "A": a, "B": {**a, "title": "B"}}
    sources = {
        f"页{i}": (f"[[en:{name}]]", set(), i)
        for i, name in enumerate(["A", "Old", "A", "B"], 1)
    }
    unmapped, missing, synced = rc.sync_category_pages(
        object(), sources, pages, {}, set(), set(), set(), set()
    )
    assert unmapped == {"New": 2} and not missing and not synced
    assert "同名" in rc.build_report(unmapped, [], [], set(), {})


def test_build_mapping_conflict():
    mapping, conflicts, _, conflicted = rc.build_mapping(
        {
            "漫画分类": "[[en:Category:Re:Zero Manga]]",
            "Re:Zero Manga": "{{Category redirect|单行本漫画}}",
        }
    )
    assert len(conflicts) == 1
    assert "Re:Zero Manga" in conflicts[0]
    assert mapping == {} and conflicted == {"Re:Zero Manga"}


def test_build_mapping_duplicate_claim():
    mapping, conflicts, _, conflicted = rc.build_mapping(
        {
            "角色": "[[en:Category:Characters]]",
            "角色2": "[[en:Category:Characters]]",
        }
    )
    assert any("多个分类声称" in c for c in conflicts)
    assert mapping == {} and conflicted == {"Characters"}


def test_build_mapping_normalizes_page_and_redirect_names():
    mapping, conflicts, hints, conflicted = rc.build_mapping(
        {
            "角色": "[[en:Category:deceased_characters]]",
            "Deceased_characters": "{{Category redirect|角色}}",
        }
    )
    assert mapping == {"Deceased characters": "角色"}
    assert conflicts == []
    assert hints == []
    assert conflicted == set()


def test_conflicted_mapping_preserves_source_lines():
    mapping, conflicts, _, conflicted = rc.build_mapping(
        {
            "角色": "[[en:Category:Characters]]",
            "角色2": "[[en:Category:Characters]]",
        }
    )
    assert mapping == {}
    assert conflicts and conflicted == {"Characters"}
    managed = set(mapping) | set(mapping.values())
    new, added, removed, unmapped, _ = rc.compute_sync(
        "正文\n[[Category:Characters]]\n[[Category:角色2]]\n",
        set(),
        ["Characters"],
        mapping,
        managed,
        set(),
        INIT_CATS,
        conflicted,
    )
    assert new is None
    assert added == removed == set()
    assert unmapped == []


def test_conflicted_page_is_fully_protected_when_target_has_valid_mapping():
    mapping, _, _, conflicted = rc.build_mapping(
        {
            "甲": "[[en:Category:A]]",
            "A": "{{Category redirect|乙}}",
            "乙": "[[en:Category:B]]",
            "B": "{{Category redirect|乙}}",
        }
    )
    assert mapping == {"B": "乙"} and conflicted == {"A"}
    managed = set(mapping) | set(mapping.values())
    new, added, removed, unmapped, init_missing = rc.compute_sync(
        "正文\n[[Category:乙]]\n",
        set(),
        ["A"],
        mapping,
        managed,
        set(),
        INIT_CATS,
        conflicted,
    )
    assert new is None
    assert added == removed == set()
    assert unmapped == [] and init_missing == []


def test_build_mapping_multiple_en_links():
    mapping, conflicts, _, conflicted = rc.build_mapping(
        {"X": "[[en:Category:A]]\n[[en:Category:B]]"}
    )
    assert any("多个 en 链接" in c for c in conflicts)
    assert mapping == {} and conflicted == {"A", "B"}


def test_build_mapping_redirect_without_interwiki_hint():
    _, _, hints, _ = rc.build_mapping({"Old Name": "{{Category redirect|新名}}"})
    assert any("无 interwiki 映射对应" in h for h in hints)


def test_build_mapping_hints_nowiki_wrapped():
    """提示里的模板写法必须 nowiki 包裹——裸写会被报告页实际转置
    （报告页因此误入 已重定向的分类，2026-09-30 实证）。"""
    import re

    _, _, hints, _ = rc.build_mapping({"角色": "[[en:Category:Characters]]"})
    assert hints
    for h in hints:
        stripped = re.sub(r"<nowiki>.*?</nowiki>", "", h, flags=re.DOTALL)
        assert "{{Category redirect" not in stripped
    _, _, hints, _ = rc.build_mapping(
        {"角色": "[[en:Category:Characters]]", "Characters": ""}
    )
    assert "<nowiki>{{Category redirect}}</nowiki>" in hints[0]


# endregion
# region resolve_en_cats
def _resp(pages, normalized=(), redirects=()):
    q = {"pages": pages}
    if normalized:
        q["normalized"] = [{"from": f, "to": t} for f, t in normalized]
    if redirects:
        q["redirects"] = [{"from": f, "to": t} for f, t in redirects]
    return {"query": q}


def _fetch(data, titles):
    from src.wiki_read import fetch_categories

    site = Mock()
    site.simple_request.return_value.submit.return_value = data
    return fetch_categories(site, titles)


def test_resolve_en_cats_plain():
    data = _resp([{"title": "A", "categories": [{"title": "Category:X"}]}])
    assert _fetch(data, ["A"]) == {"A": ["X"]}


def test_resolve_en_cats_normalized_and_redirect():
    data = _resp(
        [{"title": "C", "categories": [{"title": "Category:X"}]}],
        normalized=[("a", "A")],
        redirects=[("A", "B"), ("B", "C")],
    )
    assert _fetch(data, ["a"]) == {"a": ["X"]}


def test_resolve_en_cats_missing():
    data = _resp([{"title": "A", "missing": True}])
    assert _fetch(data, ["A"]) == {"A": None}


def test_conflict_snapshot_follows_category_continuation():
    site = Mock()
    first = {
        "title": "A",
        "revisions": [{"revid": 3, "slots": {"main": {"content": ""}}}],
    }
    cursor = {"clcontinue": "1|Zed", "continue": "||"}
    site.simple_request.return_value.submit.side_effect = [
        {**_resp([first]), "continue": cursor},
        _resp([{"title": "A", "categories": [{"title": "Category:Zed"}]}]),
    ]
    assert rc.load_page_snapshot(site, "A") == ("", {"Zed"}, 3)
    assert cursor.items() <= site.simple_request.call_args.kwargs.items()


def test_parse_page_snapshot_includes_revid():
    page = {
        "revisions": [
            {
                "revid": 123,
                "slots": {"main": {"content": "正文"}},
            }
        ],
        "categories": [{"title": "Category:角色"}],
    }
    assert rc.parse_page_snapshot(page) == ("正文", {"角色"}, 123)


def test_save_category_page_reloads_after_conflict(monkeypatch):
    calls = []

    class FakePage:
        def __init__(self, site, title):
            self.text = calls[-1][0] if calls else None

        def save(self, **kwargs):
            calls.append((self.text, kwargs))
            if len(calls) == 1:
                raise rc.EditConflictError(0)

    monkeypatch.setattr(rc.pwb, "Page", FakePage)
    monkeypatch.setattr(
        rc,
        "load_page_snapshot",
        lambda site, title: ("新快照", {"模板分类"}, 101),
        raising=False,
    )

    def recompute(text, registered):
        assert text == "新快照" and registered == {"模板分类"}
        return ("重算文本", {"新增"}, {"删除"}, [], [])

    result = rc.save_category_page(
        object(), "页面", ("旧计算文本", set(), set(), [], []), 90, recompute
    )
    assert result[0] == "重算文本"
    assert [call[1]["baserevid"] for call in calls] == [90, 101]
    assert calls[1][0] == "重算文本"
    assert calls[1][1]["nocreate"]


def test_readback_disagreement_does_not_count_as_success(monkeypatch):
    page = Mock()
    monkeypatch.setattr(rc.pwb, "Page", Mock(side_effect=[page, Mock(text="其他修订")]))
    with pytest.raises(RuntimeError, match="回读"):
        rc.save_category_page(
            object(), "页面", ("新文本", set(), set(), [], []), 1, Mock()
        )
    page.save.assert_called_once()


def test_save_category_page_conflict_can_become_noop(monkeypatch):
    calls = []

    class FakePage:
        def __init__(self, site, title):
            self.text = None

        def save(self, **kwargs):
            calls.append((self.text, kwargs))
            raise rc.EditConflictError(0)

    monkeypatch.setattr(rc.pwb, "Page", FakePage)
    monkeypatch.setattr(
        rc,
        "load_page_snapshot",
        lambda site, title: ("新快照", set(), 101),
        raising=False,
    )
    result = rc.save_category_page(
        object(),
        "页面",
        ("旧计算文本", set(), set(), [], []),
        90,
        lambda text, registered: (None, set(), set(), ["新未映射"], []),
    )
    assert result[0] is None
    assert result[3] == ["新未映射"]
    assert len(calls) == 1


def test_sync_category_pages_passes_snapshot_revid_to_save(monkeypatch):
    captured = {}

    def fake_save(site, title, result, revid, recompute):
        captured.update(title=title, revid=revid)
        return result

    monkeypatch.setattr(rc, "save_category_page", fake_save, raising=False)
    monkeypatch.setattr(rc.config, "simulate", False)
    unmapped, init_missing, synced = rc.sync_category_pages(
        object(),
        {"页面": ("正文\n[[Category:Deceased]]\n", set(), 123)},
        {},
        MAPPING,
        MANAGED,
        set(),
        INIT_CATS,
        set(),
    )
    assert captured == {"title": "页面", "revid": 123}
    assert synced == 1
    assert not unmapped and not init_missing


# endregion
# region parse_init_cats
def test_parse_init_cats_full():
    cats = rc.parse_init_cats(
        "local prefixes = { '角色', '术语' }\nlocal suffixes = { '关系', '图库' }",
        "else\n  c = '杂项'\n",
    )
    assert cats == {
        "角色",
        "术语",
        "杂项",
        "角色关系",
        "角色图库",
        "术语关系",
        "术语图库",
    }


def test_parse_init_cats_loud_on_format_change():
    import pytest

    with pytest.raises(AssertionError):
        rc.parse_init_cats("prefixes = {}", "else c = '杂项'")
    with pytest.raises(AssertionError):
        rc.parse_init_cats(
            "local prefixes = { '角色' }\nlocal suffixes = { '图库' }", ""
        )


# endregion
# region compute_sync
def test_sync_adds_before_langlinks():
    new, added, removed, _, _ = sync("正文\n[[en:A]]\n[[de:B]]\n", en_cats=["Deceased"])
    assert new == "正文\n[[Category:已故角色]]\n[[en:A]]\n[[de:B]]\n"
    assert added == {"已故角色"}
    assert removed == set()


def test_sync_init_cats_never_written_but_reported():
    """映射目标属 Init 覆盖集（角色/术语/…）：不写入，registered 缺失进报告。"""
    new, added, _, _, init_missing = sync("正文\n", en_cats=["Characters", "Deceased"])
    assert new == "正文\n[[Category:已故角色]]\n"
    assert added == {"已故角色"}
    assert init_missing == ["角色"]


def test_sync_init_cats_present_no_report():
    """registered 已含 Init 分类（标题前缀正确带入）时不报缺失。"""
    *_, init_missing = sync("正文\n", registered={"角色"}, en_cats=["Characters"])
    assert init_missing == []


def test_sync_template_provided_not_written():
    """模板带入的分类（registered 有、源码无，如 战役）不写源码行。"""
    new, added, _, _, _ = sync(
        "正文\n",
        registered={"战役"},
        en_cats=["Battles", "Deceased"],
        mapping={**MAPPING, "Battles": "战役"},
        managed=MANAGED | {"Battles", "战役"},
    )
    assert new == "正文\n[[Category:已故角色]]\n"
    assert added == {"已故角色"}


def test_sync_replaces_managed_residue():
    """en 名残留行被归一为中文名。"""
    new, _, removed, _, _ = sync("正文\n[[Category:Deceased]]\n", en_cats=["Deceased"])
    assert new == "正文\n[[Category:已故角色]]\n"
    assert removed == {"Deceased"}


def test_sync_keeps_unmanaged_lines():
    """不受管源码行（机翻待校对等）原样保留。"""
    new, _, _, _, _ = sync("正文\n[[Category:机翻待校对]]\n", en_cats=["Deceased"])
    assert "[[Category:机翻待校对]]" in new
    assert "[[Category:已故角色]]" in new


def test_sync_noop():
    text = "正文\n[[Category:已故角色]]\n"
    assert sync(text, en_cats=["Deceased"])[0] is None


def test_sync_dedups_managed_duplicates():
    """受管行重复（集合比对不可见）触发重写去重——2026-10 修德拉格之民事故形态：
    分类行当时未豁免 translation fix，sync 写旧名 → fix 改写成新名（非受管）
    → 下轮 sync 判缺失再插一条，每循环净 +1 行。"""
    text = "正文\n" + "[[Category:已故角色]]\n" * 3
    new, added, removed, _, _ = sync(text, en_cats=["Deceased"])
    assert new == "正文\n[[Category:已故角色]]\n"
    assert added == removed == set()  # 集合层面本就无增删，改动纯为去重
    assert sync(new, en_cats=["Deceased"])[0] is None  # 去重后幂等


def test_sync_dedups_scattered_duplicates():
    """重复行被不受管行隔开（事故真实形态：改写残留行位置不连续）也能收敛。"""
    text = (
        "正文\n[[Category:已故角色]]\n[[Category:机翻待校对]]\n[[Category:已故角色]]\n"
    )
    new, *_ = sync(text, en_cats=["Deceased"])
    assert new == "正文\n[[Category:已故角色]]\n[[Category:机翻待校对]]\n"


def test_sync_unmanaged_duplicates_untouched():
    """不受管源码行的重复不在本任务职责内（人工/其他流程管辖），不碰。"""
    text = "正文\n[[Category:已故角色]]\n[[Category:新搬运待整理]]\n[[Category:新搬运待整理]]\n"
    assert sync(text, en_cats=["Deceased"])[0] is None


def test_sync_removes_when_en_dropped():
    new, _, removed, _, _ = sync("正文\n[[Category:已故角色]]\n", en_cats=[])
    assert new == "正文\n"
    assert removed == {"已故角色"}


def test_sync_removes_only_managed():
    new, _, _, _, _ = sync(
        "正文\n[[Category:已故角色]]\n[[Category:新搬运待整理]]\n", en_cats=[]
    )
    assert new == "正文\n[[Category:新搬运待整理]]\n"


def test_sync_appends_at_end_without_langlinks():
    new, _, _, _, _ = sync("正文\n", en_cats=["Deceased"])
    assert new == "正文\n[[Category:已故角色]]\n"


def test_sync_insert_position_stable():
    """改写发生在原受管行位置（不漂移到文末）。"""
    new, _, _, _, _ = sync(
        "正文\n[[Category:已故角色]]\n[[en:A]]\n", en_cats=["Emilia Camp"]
    )
    assert new == "正文\n[[Category:爱蜜莉雅阵营]]\n[[en:A]]\n"


def test_sync_unmapped_reported():
    *_, unmapped, _ = sync("正文\n", en_cats=["Deceased", "Unknown X"])
    assert unmapped == ["Unknown X"]


def test_sync_excluded_not_reported():
    *_, unmapped, _ = sync("正文\n", en_cats=["Browse"], excluded={"Browse"})
    assert unmapped == []


def test_sync_excluded_overrides_mapping_and_purges():
    """不同步优先于映射：不写 desired，且既有 en 名源码行被清空。"""
    new, added, removed, unmapped, _ = sync(
        "正文\n[[Category:Deceased]]\n[[Category:机翻待校对]]\n",
        en_cats=["Deceased"],
        excluded={"Deceased"},
    )
    assert new == "正文\n[[Category:机翻待校对]]\n"
    assert added == set()
    assert removed == {"Deceased"}
    assert unmapped == []


@pytest.mark.parametrize("raw", ["Foo_Bar", "foo Bar", "Foo  Bar"])
def test_sync_category_equivalent_spellings_are_noop_not_deleted(raw):
    """源码写法与 registered 规范名仅差下划线/首字母大小写/连续空格时不误删。"""
    mapping = {"Foo Bar": "Foo Bar"}
    managed = {"Foo Bar"}
    text = f"正文\n[[Category:{raw}]]\n"
    new, added, removed, _, _ = rc.compute_sync(
        text, {"Foo Bar"}, ["Foo Bar"], mapping, managed, set(), set()
    )
    assert new is None and added == set() and removed == set()


@pytest.mark.parametrize("raw", ["Foo_Bar", "foo Bar", "Foo  Bar"])
def test_sync_category_spelling_variants_converge_in_one_pass(raw):
    """en 名残留行的非规范拼写首轮一次替换为目标分类，第二轮幂等，不先删后补。"""
    mapping = {"Foo Bar": "中文分类"}
    managed = {"Foo Bar", "中文分类"}
    text = f"正文\n[[Category:{raw}]]\n"
    # 首轮：registered 为源码行带入的规范名 Foo Bar（不得误判为模板带入而漏补中文目标）。
    new, *_ = rc.compute_sync(
        text, {"Foo Bar"}, ["Foo Bar"], mapping, managed, set(), set()
    )
    assert new == "正文\n[[Category:中文分类]]\n"
    second, added, removed, _, _ = rc.compute_sync(
        new, {"中文分类"}, ["Foo Bar"], mapping, managed, set(), set()
    )
    assert second is None and added == set() and removed == set()


def test_sync_category_duplicate_spelling_variants_dedup():
    """同一规范分类的不同拼写重复行仍按受管重复行去重并收敛。"""
    mapping = {"Foo Bar": "Foo Bar"}
    managed = {"Foo Bar"}
    text = "正文\n[[Category:Foo_Bar]]\n[[Category:Foo  Bar]]\n"
    new, *_ = rc.compute_sync(
        text, {"Foo Bar"}, ["Foo Bar"], mapping, managed, set(), set()
    )
    assert new == "正文\n[[Category:Foo Bar]]\n"
    assert (
        rc.compute_sync(new, {"Foo Bar"}, ["Foo Bar"], mapping, managed, set(), set())[
            0
        ]
        is None
    )


# endregion
# region find_autoempty
def test_find_autoempty():
    pages = {
        "Image Gallery": "[[Category:自动清空分类]]",
        "关系": "[[en:Category:Relationships]]",
    }
    assert rc.find_autoempty(pages) == {"Image Gallery"}


def test_find_autoempty_none():
    assert rc.find_autoempty({"角色": "[[en:Category:Characters]]"}) == set()


# endregion
# region build_report
def test_build_report_deterministic():
    from collections import Counter

    r1 = rc.build_report(Counter({"A": 2, "B": 1}), ["冲突X"], ["提示Y"], set(), {})
    r2 = rc.build_report(Counter({"B": 1, "A": 2}), ["冲突X"], ["提示Y"], set(), {})
    assert r1 == r2
    assert "[[:en:Category:A]]（2 个 en 页面使用）" in r1
    assert "冲突X" in r1 and "提示Y" in r1


def test_build_report_empty():
    assert "（无）" in rc.build_report(
        __import__("collections").Counter(), [], [], set(), {}
    )


def test_build_report_lists_excluded():
    from collections import Counter

    r = rc.build_report(Counter(), [], [], {"Browse", "Synopses"}, {})
    assert "== 不同步 ==" in r
    assert "<nowiki>[[en:Category:Browse]]</nowiki>" in r
    assert "<nowiki>[[en:Category:Synopses]]</nowiki>" in r


def test_build_report_lists_init_missing():
    from collections import Counter

    r = rc.build_report(Counter(), [], [], set(), {"角色:某页": ["角色"]})
    assert "== Init 覆盖缺失 ==" in r
    assert "[[:角色:某页]]（缺 [[:Category:角色]]）" in r


def test_build_report_no_stray_transclusion_or_assignment():
    """报告页自身不得引入模板转置或分类指派（2026-09-30 实证：
    <code> 不防 {{Category redirect}} 转置，[[Category:X]] 漏冒号会归类本页）。"""
    from collections import Counter

    r = rc.build_report(Counter({"A": 1}), ["c"], ["h"], {"Browse"}, {"p": ["角色"]})
    assert "{{Category redirect" not in r
    assert "[[Category:" not in r.replace("[[:Category:", "")


# endregion


# region 排除集合冲突优先级与受管边界
def test_excluded_target_not_readded_and_converges():
    """目标自身在自动清空集合：清除残留且不加回，首轮即收敛、次轮零保存。"""
    mapping = {"Image Gallery": "图库"}
    managed = {"Image Gallery", "图库"}
    excluded = {"图库"}
    text = "文字\n[[Category:图库]]\n[[en:Example]]\n"
    new, added, removed, unmapped, init_missing = rc.compute_sync(
        text, {"图库"}, ["Image Gallery"], mapping, managed, excluded, set()
    )
    assert new == "文字\n[[en:Example]]\n"
    assert added == set() and removed == {"图库"}
    assert new != text and unmapped == [] and init_missing == []
    second = rc.compute_sync(
        new, set(), ["Image Gallery"], mapping, managed, excluded, set()
    )
    assert second[0] is None


def test_excluded_target_absent_emits_no_save():
    mapping = {"Image Gallery": "图库"}
    new = rc.compute_sync(
        "文字\n[[en:Example]]\n",
        set(),
        ["Image Gallery"],
        mapping,
        {"Image Gallery", "图库"},
        {"图库"},
        set(),
    )
    assert new[0] is None and new[1] == set() and new[2] == set()


def test_excluded_en_key_reader_nav_mapping_not_purged_zh_target():
    """仅 en 键被排除：映射退为读者导航用，清 en 名残留但保留人工中文分类行。"""
    mapping = {"Image Gallery": "图库"}
    managed = {"Image Gallery", "图库"}
    excluded = {"Image Gallery"}
    text = "文字\n[[Category:Image Gallery]]\n[[Category:图库]]\n[[en:Example]]\n"
    new, added, removed, *_ = rc.compute_sync(
        text, {"图库"}, ["Image Gallery"], mapping, managed, excluded, set()
    )
    assert new == "文字\n[[Category:图库]]\n[[en:Example]]\n"
    assert added == set() and removed == {"Image Gallery"}
    assert (
        rc.compute_sync(
            new, {"图库"}, ["Image Gallery"], mapping, managed, excluded, set()
        )[0]
        is None
    )


def test_excluded_en_key_multiple_mappings_same_target_not_dropped():
    """多 en 键映射同一目标：一条被排除不误删另一条有效映射仍受管的中文目标。"""
    mapping = {"Image Gallery": "图库", "Other Gallery": "图库"}
    managed = set(mapping) | set(mapping.values())
    excluded = {"Image Gallery"}
    text = "文字\n[[Category:图库]]\n[[en:Example]]\n"
    # 另一条有效映射仍驱动目标写入与保留
    new, added, removed, *_ = rc.compute_sync(
        "文字\n[[en:Example]]\n",
        set(),
        ["Other Gallery", "Image Gallery"],
        mapping,
        managed,
        excluded,
        set(),
    )
    assert new == text and added == {"图库"} and removed == set()
    assert (
        rc.compute_sync(
            text, {"图库"}, ["Other Gallery"], mapping, managed, excluded, set()
        )[0]
        is None
    )


def test_excluded_en_key_single_source_via_main_style_mapping():
    """走 __main__ 式 managed 全量装配时，排除中文名残留清除与读者导航区分一致。"""
    cats = {
        "图库": "[[en:Category:Image Gallery]]",
        "Image Gallery": "{{Category redirect|图库}}\n[[Category:自动清空分类]]",
    }
    mapping, _, _, conflicted = rc.build_mapping(cats)
    managed = set(mapping) | set(mapping.values())
    excluded = rc.find_autoempty(cats) | rc.TRACKING_CATEGORIES
    assert excluded == {"Image Gallery"} | rc.TRACKING_CATEGORIES
    src = "文字\n[[Category:Image Gallery]]\n[[Category:图库]]\n[[en:Example]]\n"
    new, _, removed, *_ = rc.compute_sync(
        src, {"图库"}, ["Image Gallery"], mapping, managed, excluded, set(), conflicted
    )
    assert new == "文字\n[[Category:图库]]\n[[en:Example]]\n"
    assert removed == {"Image Gallery"}


# endregion
