"""src/scripts/re0_tab_sync.py 的纯函数测试（不触碰 wiki）。"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from repo_loader import load_module

ts = load_module("re0_tab_sync", "src/scripts/re0_tab_sync.py")

# 含 `}}{{Tab` 粘连行与 '''加粗''' 章行的真实形态（Template:Tab/Manga Arc 4 Volume）
MANGA_VOL_TAB = """{{Tab
|[[漫画:第1章第1卷|第1章]]
|[[漫画:第2章第1卷|第2章]]
|[[漫画:第3章第1卷|第3章]]
|'''第4章'''
}}{{Tab
|[[漫画:第4章第1卷|1]]
|[[漫画:第4章第12卷|12]]
|[[漫画:第4章第13卷|13]]
}}<noinclude>[[Category:分页模板]]</noinclude>"""

# 含前篇/后篇双条目的话数模板（Template:Tab/Manga Arc 4 Chapter 的缩样）
CHAPTER_TAB = """{{Tab
|[[漫画:第3章第1话|第3章]]
|'''第4章'''
}}
{{Tab
|[[漫画:第4章第19话前篇|19]]
|[[漫画:第4章第19话后篇|后]]
|[[漫画:第4章第20话|20]]
|[[漫画:第4章第71话|71]]
}}<noinclude>[[Category:分页模板]]</noinclude>"""

LN_TAB = """{{Tab
|[[小说:44卷|44]]
|[[小说:45卷|45]]
}}<noinclude>[[Category:分页模板]]</noinclude>"""


# region insert_tabs
def test_insert_tabs_after_todo():
    src = "{{Init}}\n{{To do}}\n{{Infobox book\n| name = X\n}}"
    assert ts.insert_tabs(src, ["Manga Arc 4 Volume"]) == (
        "{{Init}}\n{{To do}}\n{{Tab/Manga Arc 4 Volume}}\n{{Infobox book\n| name = X\n}}"
    )


def test_insert_tabs_no_todo():
    src = "{{Init}}\n{{Infobox book\n}}"
    assert ts.insert_tabs(src, ["LN"]) == "{{Init}}\n{{Tab/LN}}\n{{Infobox book\n}}"


def test_insert_tabs_glued_todo_anchors_after_init():
    """To do 与后文粘连（无独立行）时锚到 Init 后。"""
    src = "{{Init}}\n{{To do}}{{#infobox\n}}"
    assert (
        ts.insert_tabs(src, ["LN"]) == "{{Init}}\n{{Tab/LN}}\n{{To do}}{{#infobox\n}}"
    )


def test_insert_tabs_with_params():
    src = "{{Init|a=b}}\n{{To do|翻译中}}\n正文"
    assert (
        ts.insert_tabs(src, ["LN"])
        == "{{Init|a=b}}\n{{To do|翻译中}}\n{{Tab/LN}}\n正文"
    )


def test_insert_tabs_unknown_header():
    assert ts.insert_tabs("{{ hatnote }}\n{{Init}}\n", ["LN"]) is None
    assert ts.insert_tabs("", ["LN"]) is None


# region 序号/骨架工具
def test_parse_serial():
    assert ts._parse_serial("漫画:第4章第14卷") == ("漫画:第4章第", 14, "卷")
    assert ts._parse_serial("漫画:第4章第19话后篇") == ("漫画:第4章第", 19, "话后篇")
    assert ts._parse_serial("小说:45卷") == ("小说:", 45, "卷")
    assert ts._parse_serial("动画:第一季") is None
    # 序号必须取完整数字段（贪婪词干会在段内截断：45 → 词干带 4、序号 5）
    assert ts._parse_serial("小说:145卷")[1] == 145


def test_base_tail():
    assert ts._base_tail("话前篇") == "话"
    assert ts._base_tail("话後篇") == "话"
    assert ts._base_tail("卷") == "卷"


def test_series_key():
    assert ts._series_key("Manga Arc 4 Chapter 71") == "Manga Arc 4 Chapter #"
    assert ts._series_key("Re:Zero Season 2 Episode 50") == "Re:Zero Season 2 Episode #"
    # 季号保留在键内：跨季即不同键（全掩码骨架会丢失该边界）
    assert ts._series_key("Re:Zero Season 3 Episode 1") == "Re:Zero Season 3 Episode #"
    assert (
        ts._series_key("Manga Arc 4 Chapter 70 Part 1")
        == "Manga Arc 4 Chapter 70 Part #"
    )


# region insert_entry
def test_insert_entry_after_anchor_glued_template():
    """粘连模板尾插：锚 13 卷后插 14 卷，其余字节不动。"""
    out = ts.insert_entry(MANGA_VOL_TAB, "漫画:第4章第13卷", "漫画:第4章第14卷", "next")
    assert out is not None
    assert "|[[漫画:第4章第13卷|13]]\n|[[漫画:第4章第14卷|14]]\n}}" in out
    assert "}}{{Tab" in out  # 粘连保持原样
    assert out.count("[[") == MANGA_VOL_TAB.count("[[") + 1


def test_insert_entry_between_split_pair_and_next():
    """锚是后篇（显示文本非序号）也能定位，插入其后。"""
    src = CHAPTER_TAB.replace("|[[漫画:第4章第20话|20]]\n", "")
    out = ts.insert_entry(src, "漫画:第4章第19话后篇", "漫画:第4章第20话", "next")
    assert out is not None
    assert (
        "|[[漫画:第4章第19话后篇|后]]\n|[[漫画:第4章第20话|20]]\n|[[漫画:第4章第71话|71]]"
        in out
    )


def test_insert_entry_append_at_block_end():
    out = ts.insert_entry(CHAPTER_TAB, "漫画:第4章第71话", "漫画:第4章第72话", "next")
    assert out is not None
    assert "|[[漫画:第4章第71话|71]]\n|[[漫画:第4章第72话|72]]\n}}" in out


def test_insert_entry_ln():
    out = ts.insert_entry(LN_TAB, "小说:45卷", "小说:46卷", "next")
    assert out is not None
    assert "|[[小说:45卷|45]]\n|[[小说:46卷|46]]\n}}" in out


def test_insert_entry_previous_direction():
    src = "{{Tab\n|[[小说:44卷|44]]\n|[[小说:46卷|46]]\n}}"
    out = ts.insert_entry(src, "小说:46卷", "小说:45卷", "previous")
    assert out == "{{Tab\n|[[小说:44卷|44]]\n|[[小说:45卷|45]]\n|[[小说:46卷|46]]\n}}"


def test_insert_entry_wrong_direction_order_rejected():
    """序号方向与链不一致（en 链回环/乱序）→ 拒绝。"""
    assert ts.insert_entry(LN_TAB, "小说:45卷", "小说:44卷", "next") is None
    assert ts.insert_entry(LN_TAB, "小说:44卷", "小说:45卷", "previous") is None


def test_insert_entry_split_target_rejected():
    """拆分篇目标（双条目写法）转人工。"""
    assert (
        ts.insert_entry(CHAPTER_TAB, "漫画:第4章第71话", "漫画:第4章第72话后篇", "next")
        is None
    )


def test_insert_entry_comment_block_rejected():
    src = "{{Tab\n|[[小说:44卷|44]]\n|[[小说:45卷|45]]\n<!--暂未搬运--><!--|[[小说:46卷|46]]-->\n}}"
    assert ts.insert_entry(src, "小说:45卷", "小说:46卷", "next") is None


def test_insert_entry_duplicate_anchor_rejected():
    """锚在模板中出现多次（如章行+内容行各一次）→ 歧义拒绝。"""
    src = (
        "{{Tab\n|[[漫画:第3章第1话|第3章]]\n}}\n"
        "{{Tab\n|[[漫画:第3章第1话|1]]\n|[[漫画:第3章第2话|2]]\n}}"
    )
    assert (
        ts.insert_entry(src, "漫画:第3章第1话", "漫画:第3章第0话", "previous") is None
    )


def test_insert_entry_nonnumeric_display_no_proof():
    """OVA 类显示文本非序号的块：无数字显示佐证 → 拒绝。"""
    src = "{{Tab\n|[[动画:OVA1|OVA1]]\n|[[动画:OVA2|OVA2]]\n}}"
    assert ts.insert_entry(src, "动画:OVA2", "动画:OVA3", "next") is None


def test_insert_entry_cross_stem_rejected():
    assert ts.insert_entry(LN_TAB, "小说:45卷", "漫画:第4章第46卷", "next") is None


def test_insert_entry_unclosed_block():
    src = "{{Tab\n|[[小说:44卷|44]]\n|[[小说:45卷|45]]\n"
    assert ts.insert_entry(src, "小说:45卷", "小说:46卷", "next") is None


# region pick_template
def test_pick_template_unique():
    """话/卷词尾不同，锚定不会选错模板。"""
    srcs = {"Manga Arc 4 Volume": MANGA_VOL_TAB, "Manga Arc 4 Chapter": CHAPTER_TAB}
    tab, why = ts.pick_template(srcs, "漫画:第4章第13卷", "漫画:第4章第14卷", "next")
    assert tab == "Manga Arc 4 Volume" and why is None


def test_pick_template_no_hit():
    tab, why = ts.pick_template({"LN": LN_TAB}, "小说:47卷", "小说:48卷", "next")
    assert tab is None and "无唯一锚定位" in why


def test_pick_template_ambiguous():
    srcs = {"A": LN_TAB, "B": LN_TAB}
    tab, why = ts.pick_template(srcs, "小说:45卷", "小说:46卷", "next")
    assert tab is None and "多个模板" in why


# region mount_candidates / append_candidates
def _pages(tabs_by_page, en_by_page=None):
    return {
        t: {"en": (en_by_page or {}).get(t, ""), "tabs": tabs}
        for t, tabs in tabs_by_page.items()
    }


def test_mount_candidates_unanimous():
    pages = _pages(
        {"P": {"Tab/LN"}, "Q": {"Tab/LN"}, "R": set(), "X": set()},
        {"P": "Volume 1", "Q": "Volume 2", "R": "Volume 3", "X": "Volume 4"},
    )
    checks = [
        {"zh_target": "P"},
        {"zh_target": "Q"},
        {"zh_target": "R"},
        {"zh_target": None},
    ]
    tabs, why = ts.mount_candidates("X", checks, pages, {"Tab/LN": {"P", "Q"}})
    assert tabs == ["Tab/LN"] and why is None


def test_mount_candidates_disagree():
    pages = _pages(
        {"P": {"Tab/S2"}, "Q": {"Tab/S4"}, "X": set()},
        {"P": "Episode 50", "Q": "Episode 52", "X": "Episode 51"},
    )
    checks = [{"zh_target": "P"}, {"zh_target": "Q"}]
    tabs, why = ts.mount_candidates("X", checks, pages, {})
    assert tabs is None and "不一致" in why


def test_mount_candidates_series_key_filter():
    """跨季边界的邻居（en 系列键不同）不投票：全被过滤 → 转人工而非挂错。"""
    pages = _pages(
        {"P": {"Tab/S2"}, "X": set()},
        {"P": "Re:Zero Season 2 Episode 50", "X": "Re:Zero Season 3 Episode 1"},
    )
    tabs, why = ts.mount_candidates("X", [{"zh_target": "P"}], pages, {})
    assert tabs is None and "无同系列键" in why


def test_mount_candidates_no_tabbed_neighbor():
    pages = _pages({"A": set(), "X": set()}, {"A": "Volume 1", "X": "Volume 2"})
    tabs, why = ts.mount_candidates("X", [{"zh_target": "A"}], pages, {})
    assert tabs is None and "无同系列键" in why


def test_mount_candidates_linkset_guard():
    """候选模板链接集不含任何邻居 → 拒绝（同源校验）。"""
    pages = _pages({"A": {"Tab/LN"}, "X": set()}, {"A": "Volume 1", "X": "Volume 2"})
    tabs, why = ts.mount_candidates(
        "X", [{"zh_target": "A"}], pages, {"Tab/LN": {"无关页"}}
    )
    assert tabs is None and "链接集" in why


def test_append_candidates_two_hop():
    pages = _pages({"P": {"Tab/S2"}, "动画:第二季": {"Tab/S2", "Tab/Extra"}})
    tab_links = {"Tab/S2": {"动画:第二季", "动画:第49集"}}
    cands = ts.append_candidates("P", pages, tab_links)
    assert cands == ["Tab/Extra", "Tab/S2"]


# region 占位注释激活
EX_TAB = """{{Tab
|[[小说:狮子王所见之梦/梗概|Ex1 狮子王所见之梦]]
|[[小说:绯色姬谭/梗概|Ex5 绯色姬谭]]
<!--|[[小说:劍鬼戰歌/梗概|Ex6 劍鬼戰歌]]-->
}}<noinclude>[[Category:分页模板]]</noinclude>"""


def test_activate_placeholder_redirect_target():
    """占位目标经重定向归一后存在 → 去注释并改指终态，显示文本保留。"""
    out, activated = ts.activate_placeholders(
        EX_TAB, {"小说:劍鬼戰歌/梗概": "小说:剑鬼战歌/梗概"}
    )
    assert activated == ["小说:剑鬼战歌/梗概"]
    assert "|[[小说:剑鬼战歌/梗概|Ex6 劍鬼戰歌]]\n" in out
    assert "<!--" not in out.split("}}")[0]


def test_activate_placeholder_redlink_stays():
    """目标不存在 → 占位保持注释，逐字节不动。"""
    out, activated = ts.activate_placeholders(EX_TAB, {})
    assert activated == [] and out == EX_TAB


def test_activate_placeholder_with_note_prefix():
    """SOP 的 <!--暂未搬运--> 前注形态。"""
    src = "{{Tab\n|[[小说:1卷/梗概|1]]\n<!--暂未搬运--><!--|[[小说:2卷/梗概|2]]-->\n}}"
    out, activated = ts.activate_placeholders(src, {"小说:2卷/梗概": "小说:2卷/梗概"})
    assert activated == ["小说:2卷/梗概"]
    assert out == "{{Tab\n|[[小说:1卷/梗概|1]]\n|[[小说:2卷/梗概|2]]\n}}"


def test_activate_placeholder_no_display():
    src = "{{Tab\n<!--|[[小说:9卷/梗概]]-->\n}}"
    out, activated = ts.activate_placeholders(src, {"小说:9卷/梗概": "小说:9卷/梗概"})
    assert out == "{{Tab\n|[[小说:9卷/梗概]]\n}}"
    assert activated == ["小说:9卷/梗概"]


def test_activate_placeholder_non_entry_comment_untouched():
    """含链接的说明注释不是占位行，不激活。"""
    src = "{{Tab\n<!-- 注：[[小说:X]] 待议 -->\n|[[小说:Y|Y]]\n}}"
    out, activated = ts.activate_placeholders(src, {"小说:X": "小说:X"})
    assert activated == [] and out == src


class FakeSite:
    """最小 MW fv2 查询替身，供真实 query_pages/batch_query 调用。"""

    def __init__(self, texts, redirs=None):
        self.texts = texts
        self.redirs = redirs or {}

    def allpages(self, namespace=0, **kwargs):
        assert namespace == 0
        assert kwargs.get("filterredir") is False
        titles = [
            t
            for t in self.texts
            if not t.startswith(("Template:", "User:", "Category:", "File:"))
        ]
        return [SimpleNamespace(title=lambda t=t: t) for t in titles]

    def simple_request(self, **kwargs):
        params = dict(kwargs)
        requested = params["titles"].split("|")
        pages, normalized, redirects = [], [], []
        seen_final = set()
        for req in requested:
            cur = ts.norm(req)
            if cur != req:
                normalized.append({"from": req, "to": cur})
            while cur in self.redirs:
                nxt = self.redirs[cur]
                redirects.append({"from": cur, "to": nxt})
                cur = nxt
            if cur in seen_final:
                continue  # MW 对解析到同一终态页的多个请求只返回一条 page
            seen_final.add(cur)
            if cur not in self.texts:
                pages.append({"title": cur, "missing": True})
                continue
            pg = {"title": cur}
            if "revisions" in params.get("prop", "").split("|"):
                pg["revisions"] = [
                    {
                        "revid": 1,
                        "slots": {"main": {"content": self.texts[cur]}},
                    }
                ]
            pages.append(pg)
        query = {"pages": pages}
        if normalized:
            query["normalized"] = normalized
        if redirects:
            query["redirects"] = redirects
        return SimpleNamespace(submit=lambda: {"query": query})


class FakePage:
    def __init__(self, wiki, title):
        self._wiki = wiki
        self._title = title
        self.text = wiki["texts"].get(title, "")
        self.latest_revision = SimpleNamespace(revid=41)

    def exists(self):
        return self._title in self._wiki["texts"]

    def save(self, summary="", bot=True, **kwargs):
        if self._title == ts.REPORT_PAGE:
            assert kwargs.pop("apply_cosmetic_changes") is False
        if self.exists():
            assert kwargs == {"baserevid": 41, "nocreate": True}
        else:
            assert kwargs == {"createonly": True}
        self._wiki["saves"].append((self._title, self.text))
        self._wiki["texts"][self._title] = self.text


def _install_fake_wiki(monkeypatch, texts, redirs=None, simulate=False):
    wiki = {"texts": dict(texts), "saves": []}
    site = FakeSite(wiki["texts"], redirs)
    fake_pwb = SimpleNamespace(
        Page=lambda s, title: FakePage(wiki, title),
        Site=lambda *a, **k: site,
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
    )
    monkeypatch.setattr(ts, "script_args", lambda: False)
    monkeypatch.setattr(ts, "zh_site", lambda: site)
    monkeypatch.setattr(ts, "pwb", fake_pwb)
    monkeypatch.setattr(ts, "config", SimpleNamespace(simulate=simulate))
    monkeypatch.setattr(ts.reports, "pwb", fake_pwb)
    monkeypatch.setattr(ts.reports, "config", ts.config)
    monkeypatch.setattr(ts.reports, "check_zh_site", lambda *a, **kw: None)
    return wiki, site


# region 精确 Tab 块与直接锚
def test_insert_entry_anchor_in_other_template_rejected():
    src = (
        "{{Tab\n|[[小说:44卷|44]]\n|[[小说:45卷|45]]\n}}\n"
        "{{Other\n|[[小说:60卷|60]]\n}}\n"
    )
    assert ts.insert_entry(src, "小说:60卷", "小说:61卷", "next") is None


def test_insert_entry_nested_anchor_not_direct_rejected():
    src = (
        "{{Tab\n|[[小说:44卷|44]]\n"
        "|param = {{Other\n|[[小说:45卷|45]]\n}}\n"
        "|[[小说:50卷|50]]\n}}"
    )
    assert ts.insert_entry(src, "小说:45卷", "小说:46卷", "next") is None
    # 正例：外层直接锚不受同块内嵌套模板影响（块内无注释）
    ok = ts.insert_entry(src, "小说:44卷", "小说:45卷", "next")
    assert ok is None  # 45 已在块内（嵌套处），防重复插入亦拒绝
    ok2 = ts.insert_entry(src, "小说:50卷", "小说:51卷", "next")
    assert ok2 is not None and "|[[小说:50卷|50]]\n|[[小说:51卷|51]]" in ok2


def test_insert_entry_inner_close_braces_do_not_hide_comment():
    src = (
        "{{Tab\n|[[小说:44卷|44]]\n|[[小说:45卷|45]]\n"
        "|note = {{Inner\n|x=1\n}}\n"
        "<!-- 有意注释占位 -->\n}}"
    )
    assert ts.insert_entry(src, "小说:45卷", "小说:46卷", "next") is None

    no_comment = src.replace("<!-- 有意注释占位 -->\n", "")
    out = ts.insert_entry(no_comment, "小说:45卷", "小说:46卷", "next")
    assert out is not None
    assert "|[[小说:45卷|45]]\n|[[小说:46卷|46]]\n|note = {{Inner" in out


def test_insert_entry_duplicate_target_rejected():
    assert ts.insert_entry(LN_TAB, "小说:44卷", "小说:45卷", "next") is None


def test_do_append_comment_only_target_not_duplicate_not_solved(monkeypatch):
    src = "{{Tab\n|[[小说:45卷|45]]\n}}\n{{Tab\n<!--|[[小说:46卷|46]]-->\n}}"
    wiki, site = _install_fake_wiki(monkeypatch, {"Template:Tab/LN": src})
    why = ts.do_append(site, "LN", "小说:45卷", "小说:46卷", "next", True)
    assert why is not None  # 仅在注释占位里，不能算已解决
    assert wiki["saves"] == []
    assert wiki["texts"]["Template:Tab/LN"] == src


def test_do_append_live_alias_no_duplicate_save(monkeypatch):
    src = "{{Tab\n|[[小说:45卷|45]]\n}}\n"
    wiki, site = _install_fake_wiki(
        monkeypatch,
        {"Template:Tab/LN": src, "小说:45卷旧名": "正文", "小说:45卷": "正文"},
        redirs={"小说:45卷旧名": "小说:45卷"},
    )
    why = ts.do_append(site, "LN", "小说:44卷", "小说:45卷旧名", "next", True)
    assert why is None  # 目标已活链接在模板中（重定向归终态判定）
    assert wiki["saves"] == []  # 未重复插入
    assert wiki["texts"]["Template:Tab/LN"] == src


def test_do_mount_ignores_commented_tab_and_simulate_no_write(monkeypatch):
    src = "{{Init}}\n<!-- {{Tab/LN}} -->\n正文\n"
    wiki, site = _install_fake_wiki(monkeypatch, {"小说:1卷": src}, simulate=False)
    assert ts.do_mount(site, "小说:1卷", ["LN"], True) is None
    assert len(wiki["saves"]) == 1
    saved = wiki["texts"]["小说:1卷"]
    assert "<!-- {{Tab/LN}} -->" in saved
    assert saved.startswith("{{Init}}\n{{Tab/LN}}\n")

    wiki2, site2 = _install_fake_wiki(monkeypatch, {"小说:2卷": src}, simulate=True)
    why = ts.do_mount(site2, "小说:2卷", ["LN"], True)
    assert why is not None and wiki2["saves"] == []


def test_unconfirmed_tab_save_is_not_counted(monkeypatch):
    _, site = _install_fake_wiki(monkeypatch, {"小说:1卷": "{{Init}}\n正文"})
    monkeypatch.setattr(FakePage, "save", lambda *a, **k: None)
    with pytest.raises(RuntimeError, match="回读"):
        ts.do_mount(site, "小说:1卷", ["LN"], True)


def test_do_append_simulate_blocks_write_even_when_write_true(monkeypatch):
    wiki, site = _install_fake_wiki(
        monkeypatch, {"Template:Tab/LN": LN_TAB}, simulate=True
    )
    why = ts.do_append(site, "LN", "小说:45卷", "小说:46卷", "next", True)
    assert why is not None
    assert wiki["saves"] == []


def test_activate_placeholders_nowiki_and_unrelated_comment_untouched():
    src = (
        "{{Tab\n"
        "<nowiki>\n<!--|[[小说:9卷|9]]-->\n</nowiki>\n"
        "<!--说明 [[小说:8卷]]-->\n"
        "<!--暂未搬运--><!--|[[小说:2卷|2]]-->\n"
        "}}"
    )
    live = {"小说:9卷": "小说:9卷", "小说:8卷": "小说:8卷", "小说:2卷": "小说:2卷"}
    out, activated = ts.activate_placeholders(src, live)
    assert activated == ["小说:2卷"]
    assert "<nowiki>\n<!--|[[小说:9卷|9]]-->\n</nowiki>" in out
    assert "<!--说明 [[小说:8卷]]-->" in out
    assert "|[[小说:2卷|2]]" in out


def test_activatable_targets_nowiki_placeholder_ignored(monkeypatch):
    src = "<nowiki>\n<!--|[[小说:9卷|9]]-->\n</nowiki>\n<!--|[[小说:2卷旧|2]]-->\n"
    texts = {
        "Template:Tab/Ex": src,
        "小说:9卷": "正文",
        "小说:2卷": "正文",
    }
    _wiki, site = _install_fake_wiki(
        monkeypatch, texts, redirs={"小说:2卷旧": "小说:2卷"}
    )
    pages = {
        "小说:9卷": {"en": "", "tabs": set()},
        "小说:2卷": {"en": "", "tabs": set()},
    }
    got = ts.activatable_targets({"Template:Tab/Ex": src}, pages, site)
    assert got == {"小说:2卷旧": "小说:2卷"}


def test_process_dry_run_and_simulate_leave_unwritten_and_pending_activation(
    monkeypatch,
):
    ex_src = "{{Tab\n<!--暂未搬运--><!--|[[小说:46卷|46]]-->\n}}"
    ln_src = "{{Tab\n|[[小说:45卷|45]]\n}}"
    texts = {
        "Template:Tab/Ex": ex_src,
        "Template:Tab/LN": ln_src,
        "小说:46卷": "正文",
    }
    pages = {
        "小说:45卷": {"en": "Vol 45", "tabs": {"LN"}},
        "小说:46卷": {"en": "Vol 46", "tabs": {"LN"}},
    }
    checks = [
        {
            "zh_page": "小说:45卷",
            "direction": "next",
            "en_target": "Vol 46",
            "zh_target": "小说:46卷",
            "en_redlink": False,
        }
    ]
    uncovered = [(checks[0], ts.REASON_NOT_IN_TAB)]
    tab_links = {"LN": {"小说:45卷"}, "Ex": {"小说:46卷"}}
    tab_links_live = {"LN": {"小说:45卷"}, "Ex": set()}
    tab_src = {"Template:Tab/Ex": ex_src, "Template:Tab/LN": ln_src}

    for write, simulate in ((False, False), (False, True), (True, True)):
        wiki, site = _install_fake_wiki(monkeypatch, texts, simulate=simulate)
        leftovers, edits = ts.process(
            uncovered,
            checks,
            pages,
            tab_links,
            tab_links_live,
            tab_src,
            site,
            write,
        )
        assert edits == 0
        assert wiki["saves"] == []
        assert any("待激活" in item for item in leftovers)
        # 未写入的补条目/自身条目候选不能被算作已修好而消失
        assert any("小说:46卷" in item for item in leftovers)
        assert any("补" in item or "缺自身条目" in item for item in leftovers)
        report = ts.build_report(leftovers, [])
        assert "待激活" in report and "小说:46卷" in report


def test_main_final_review_keeps_unwritten_candidate_and_simulate_no_write(
    monkeypatch,
):
    texts = {
        "小说:44卷": "{{Init}}\n{{Tab/LN}}\n正文",
        "小说:45卷": "{{Init}}\n正文",
        "小说:46卷": "{{Init}}\n正文",
        "Template:Tab/LN": LN_TAB,
        "User:IchiSanNi/tab_sync": "旧报告",
    }

    orig_build = ts.build_report

    for simulate in (False, True):
        wiki, site = _install_fake_wiki(monkeypatch, texts, simulate=simulate)
        monkeypatch.setattr(ts, "MAX_ROUNDS", 1)
        monkeypatch.setattr(
            ts.pwb,
            "Site",
            lambda *a, _s=site, **k: _s,
        )
        # zh 与 en 站点：zh 用 fake site，en 不影响（collect_checks 被替身）
        monkeypatch.setattr(ts, "check_splits", lambda en, pages, sg: ([], 0))

        audit_round = {"n": 0}

        def fake_scan_zh(zh_site, _wiki=wiki):
            pages = {}
            for t in ("小说:44卷", "小说:45卷", "小说:46卷"):
                src = _wiki["texts"][t]
                tabs = {
                    m.split("/")[-1]
                    for m in ts.re.findall(r"\{\{Tab/([^}\n]+)\}\}", src)
                }
                pages[t] = {"en": f"Vol {t.split(':')[1][:-1]}", "tabs": tabs}
            en2zh = {v["en"]: k for k, v in pages.items()}
            return pages, en2zh, {}

        def fake_collect_checks(en_site, pages, en2zh, _audit=audit_round):
            # 第 1 轮只暴露 P1（邻居 P0 有 Tab）；第 2 轮（最终复核）暴露链式新出现的 P2
            if _audit["n"] == 0:
                _audit["n"] += 1
                return [
                    {
                        "zh_page": "小说:45卷",
                        "direction": "previous",
                        "en_target": "Vol 44",
                        "zh_target": "小说:44卷",
                        "en_redlink": False,
                    }
                ]
            return [
                {
                    "zh_page": "小说:46卷",
                    "direction": "next",
                    "en_target": "Vol 45",
                    "zh_target": "小说:45卷",
                    "en_redlink": False,
                }
            ]

        monkeypatch.setattr(ts, "scan_zh", fake_scan_zh)
        monkeypatch.setattr(ts, "collect_checks", fake_collect_checks)
        monkeypatch.setattr(
            ts,
            "load_tab_links",
            lambda zh_site, pages: (
                {"LN": {"小说:44卷", "小说:45卷"}},
                {"LN": {"小说:44卷"}},
                {"Template:Tab/LN": LN_TAB},
            ),
        )
        monkeypatch.setattr(ts, "check_splits", lambda en, pages, sg: ([], 0))

        reports = []

        def spy_build(leftovers, mismatches, _reports=reports):
            _reports.append((list(leftovers), mismatches))
            return orig_build(leftovers, mismatches)

        monkeypatch.setattr(ts, "build_report", spy_build)

        if simulate:
            # __main__ 逻辑抽到 main() 时可直接调用；同时兼容旧版 exec 入口检测
            if hasattr(ts, "main"):
                ts.main()
            else:
                pytest.fail("缺少可测试的 main() 入口")
            assert wiki["saves"] == []  # 模拟无写（含报告页）
            assert reports and reports[-1][0]  # 模拟未写入候选不能从遗留中消失
        else:
            if hasattr(ts, "main"):
                ts.main()
            else:
                pytest.fail("缺少可测试的 main() 入口")
            report_saves = [
                txt
                for title, txt in wiki["saves"]
                if title == "User:IchiSanNi/tab_sync"
            ]
            assert report_saves
            # P2 在第 2 轮（最终复核 write=False）才被审计发现，未写入不得算修好
            assert "小说:46卷" in report_saves[-1]
            assert "{{Tab/" not in wiki["texts"]["小说:46卷"]


def test_insert_entry_crlf_and_same_line_block_close():
    cr = chr(13)
    crlf_src = (
        "{{Tab" + cr + "\n"
        "|[[小说:44卷|44]]" + cr + "\n"
        "|[[小说:45卷|45]]" + cr + "\n"
        "}}" + cr + "\n"
    )
    out = ts.insert_entry(crlf_src, "小说:45卷", "小说:46卷", "next")
    assert out is not None
    assert cr + "\n|[[小说:46卷|46]]" + cr + "\n}}" in out
    # 除新增行外所有原换行保持 CRLF，无裸 LF 混入
    stripped = out.replace(cr + "\n", "")
    assert "\n" not in stripped

    same_line = "{{Tab\n|[[小说:44卷|44]]\n|[[小说:45卷|45]]}}"
    out2 = ts.insert_entry(same_line, "小说:45卷", "小说:46卷", "next")
    assert out2 == "{{Tab\n|[[小说:44卷|44]]\n|[[小说:45卷|45]]\n|[[小说:46卷|46]]}}"


def test_append_entry_already_live_after_prior_write_not_leftover(monkeypatch):
    # 同轮前序写入已把 46 写进模板：batch_query 返回含 46 活链接的最新源码
    latest_src = "{{Tab\n|[[小说:45卷|45]]\n|[[小说:46卷|46]]\n}}"
    _, site = _install_fake_wiki(
        monkeypatch, {"Template:Tab/LN": latest_src, "小说:46卷": "正文"}
    )
    pages = {
        "小说:45卷": {"en": "Vol 45", "tabs": {"LN"}},
    }
    c = {
        "zh_page": "小说:45卷",
        "direction": "next",
        "en_target": "Vol 46",
        "zh_target": "小说:46卷",
    }
    assert ts.append_entry(site, c, pages, {"LN": {"小说:45卷"}}, True) is None


def test_main_end_to_end_converges_and_second_run_zero_saves(monkeypatch):
    zh_texts = {
        "小说:44卷": "{{Init}}\n{{Tab/LN}}\n[[en:Vol 44]]\n正文",
        "小说:45卷": "{{Init}}\n[[en:Vol 45]]\n正文",
        "Template:Tab/LN": "{{Tab\n|[[小说:44卷|44]]\n}}",
    }
    en_texts = {
        "Vol 44": "{{Infobox book\n|next = [[Vol 45]]\n}}",
        "Vol 45": "{{Infobox book\n|previous = [[Vol 44]]\n}}",
    }
    wiki, zh_site = _install_fake_wiki(monkeypatch, zh_texts, simulate=False)
    en_site = FakeSite(en_texts)
    monkeypatch.setattr(
        ts.pwb,
        "Site",
        lambda lang=None, *a, **k: en_site if lang == "en" else zh_site,
    )

    ts.main()

    assert wiki["texts"]["小说:45卷"].startswith("{{Init}}\n{{Tab/LN}}\n")
    assert "|[[小说:44卷|44]]\n|[[小说:45卷|45]]" in wiki["texts"]["Template:Tab/LN"]
    report = wiki["texts"][ts.REPORT_PAGE]
    assert "（无）" in report
    assert "小说:45卷" not in report

    # 已收敛后再次正式运行：审计零待办、报告无变化 → 完全不写
    wiki["saves"].clear()
    ts.main()
    assert wiki["saves"] == []


@pytest.mark.parametrize(
    "mode,a,b,should_write",
    [
        ("same", "Vol 46", "Vol 46", True),
        ("different alias", "Old Vol 46", "Vol 46", True),
        ("different final", "Vol 46", "Side Novel 46", False),
        ("cross", "Side Novel 46", "Side Novel 46", False),
    ],
)
def test_main_series_identity_uses_final_en_titles_two_runs_and_simulate(
    monkeypatch, mode, a, b, should_write
):
    """补链按跳转终态判系列而非重定向前别名：正反例断言模板、报告与次轮零改动。"""

    def run_once(simulate=False):
        zh_texts = {
            "Template:Tab/LN": LN_TAB,
            "小说:45卷": "{{Init}}\n{{Tab/LN}}\n正文\n[[en:Vol 45]]",
            "小说:46卷": f"{{{{Init}}}}\n正文\n[[en:{b}]]",
        }
        wiki, zh_site = _install_fake_wiki(monkeypatch, zh_texts, simulate=simulate)
        en_site = FakeSite(
            {"Vol 45": f"{{{{Infobox book|next = [[{a}]]}}}}", b: "内容"},
            {a: b} if a != b else {},
        )
        monkeypatch.setattr(
            ts.pwb,
            "Site",
            lambda lang=None, *a_, _en=en_site, _zh=zh_site, **k: (
                _en if lang == "en" else _zh
            ),
        )
        ts.main()
        return wiki

    wiki = run_once(simulate=False)
    saved_tab = wiki["texts"]["Template:Tab/LN"]
    report = wiki["texts"][ts.REPORT_PAGE]
    if should_write:
        assert "|[[小说:45卷|45]]\n|[[小说:46卷|46]]" in saved_tab
        assert "小说:46卷" in ts.link_sets(saved_tab)[1]
        assert "=== 未覆盖与未写入遗留 ===\n（无）" in report
        assert "跨系列" not in report
    else:
        assert saved_tab == LN_TAB
        assert "小说:46卷" not in ts.link_sets(saved_tab)[1]
        section = report.split("=== 未覆盖与未写入遗留 ===\n", 1)[1].split(
            "=== 拆分对应失配 ===", 1
        )[0]
        assert "小说:46卷" in section and "跨系列边界" in section

    wiki["saves"].clear()
    ts.main()
    assert wiki["saves"] == []

    sim_wiki = run_once(simulate=True)
    assert sim_wiki["saves"] == []
    assert sim_wiki["texts"]["Template:Tab/LN"] == LN_TAB


def test_main_source_en_alias_resolves_to_final_for_series_key(monkeypatch):
    """发起页自身 [[en:]] 也是别名时，来源系列键同样按解析终态取。"""
    zh_texts = {
        "小说:45卷": "{{Init}}\n{{Tab/LN}}\n正文\n[[en:Old Vol 45]]",
        "小说:46卷": "{{Init}}\n正文\n[[en:Vol 46]]",
        "Template:Tab/LN": LN_TAB,
    }
    wiki, zh_site = _install_fake_wiki(monkeypatch, zh_texts, simulate=False)
    en_site = FakeSite(
        {
            "Vol 45": "{{Infobox book|next = [[Vol 46]]}}",
            "Vol 46": "正文",
        },
        {"Old Vol 45": "Vol 45"},
    )
    monkeypatch.setattr(
        ts.pwb,
        "Site",
        lambda lang=None, *a, **k: en_site if lang == "en" else zh_site,
    )
    ts.main()
    assert "|[[小说:46卷|46]]" in wiki["texts"]["Template:Tab/LN"]
    assert "=== 未覆盖与未写入遗留 ===\n（无）" in wiki["texts"][ts.REPORT_PAGE]

    # 挂载表决同样按邻居 en_final（而非别名原文）判系列
    pages: dict[str, dict] = {
        "小说:44卷": {"en": "Old Vol 44", "en_final": "Vol 44", "tabs": {"LN"}},
        "小说:46卷": {"en": "Old Vol 46", "en_final": "Vol 46", "tabs": set()},
        "小说:SN": {"en": "Vol 47", "en_final": "Side Novel 47", "tabs": {"Tab/SN"}},
    }
    tabs, why = ts.mount_candidates(
        "小说:46卷",
        [{"zh_target": "小说:44卷"}, {"zh_target": "小说:SN"}],
        pages,
        {"LN": {"小说:44卷"}, "Tab/SN": {"小说:SN"}},
    )
    assert tabs == ["LN"] and why is None
    pages["小说:46卷"]["en_final"] = None
    tabs_bad, why_bad = ts.mount_candidates(
        "小说:46卷", [{"zh_target": "小说:44卷"}], pages, {"LN": {"小说:44卷"}}
    )
    assert tabs_bad is None and why_bad is not None


def test_unconfirmed_or_cross_final_blocks_append_and_self_entry(monkeypatch):
    """终态未确认或终态跨系列时：补条目与自身条目兜底均不强插、保留报告。"""
    ln_src = "{{Tab\n|[[小说:44卷|44]]\n}}"
    wiki, site = _install_fake_wiki(
        monkeypatch, {"Template:Tab/LN": ln_src, "小说:45卷": "正文"}
    )
    pages: dict[str, dict] = {
        "小说:44卷": {"en": "Vol 44", "en_final": "Vol 44", "tabs": {"LN"}},
        "小说:45卷": {"en": "Vol 45", "en_final": "Vol 45", "tabs": {"LN"}},
    }
    c = {
        "zh_page": "小说:44卷",
        "direction": "next",
        "en_target": "Vol 45",
        "en_target_final": None,
        "en_source_final": "Vol 44",
        "zh_target": "小说:45卷",
    }
    leftover = ts.append_entry(site, c, pages, {"LN": {"小说:44卷"}}, True)
    assert leftover is not None and "小说:45卷" in leftover
    assert wiki["texts"]["Template:Tab/LN"] == ln_src and wiki["saves"] == []

    p = "小说:45卷"
    pages[p] = {"en": "Old Vol 45", "en_final": "Vol 45", "tabs": {"LN"}}
    pages["小说:44卷"] = {"en": "Vol 44", "en_final": "Side Novel 44", "tabs": {"LN"}}
    src_p = "{{Tab\n|[[小说:44卷|44]]\n|[[小说:99卷|99]]\n}}"
    wiki2, site2 = _install_fake_wiki(
        monkeypatch, {"Template:Tab/LN": src_p, p: "正文"}
    )
    checks = [{"zh_page": p, "direction": "previous", "zh_target": "小说:44卷"}]
    leftovers, edits = ts.self_entry_step(
        pages, checks, {"LN": {"小说:44卷", "小说:99卷"}}, set(), site2, True
    )
    assert leftovers and edits == 0 and wiki2["saves"] == []
    assert wiki2["texts"]["Template:Tab/LN"] == src_p

    # 正对照：邻居终态确认为同系列（发起页来源 en 原文仍是别名）→ 正常补自身条目
    pages["小说:44卷"]["en_final"] = "Vol 44"
    leftovers2, edits2 = ts.self_entry_step(
        pages, checks, {"LN": {"小说:44卷", "小说:99卷"}}, set(), site2, True
    )
    assert leftovers2 == [] and edits2 == 1
    assert "|[[小说:45卷|45]]" in wiki2["texts"]["Template:Tab/LN"]

    # 自身 en 终态未确认（en_final=None）同样不作锚强插
    wiki3, site3 = _install_fake_wiki(
        monkeypatch, {"Template:Tab/LN": src_p, p: "正文"}
    )
    pages[p]["en_final"] = None
    leftovers3, edits3 = ts.self_entry_step(
        pages, checks, {"LN": {"小说:44卷", "小说:99卷"}}, set(), site3, True
    )
    assert leftovers3 and edits3 == 0 and wiki3["saves"] == []


@pytest.mark.parametrize("tab_call", ["{{Template:Tab/LN}}", "{{模板:Tab/LN}}"])
def test_main_prefixed_tab_not_mounted_twice(monkeypatch, tab_call):
    zh_texts = {
        "小说:44卷": "{{Init}}\n{{Tab/LN}}\n[[en:Vol 44]]\n正文",
        "小说:45卷": f"{{{{Init}}}}\n{tab_call}\n[[en:Vol 45]]\n正文",
        "Template:Tab/LN": "{{Tab\n|[[小说:44卷|44]]\n|[[小说:45卷|45]]\n}}",
    }
    en_texts = {
        "Vol 44": "{{Infobox book\n|next = [[Vol 45]]\n}}",
        "Vol 45": "{{Infobox book\n|previous = [[Vol 44]]\n}}",
    }
    wiki, zh_site = _install_fake_wiki(monkeypatch, zh_texts, simulate=False)
    en_site = FakeSite(en_texts)
    monkeypatch.setattr(
        ts.pwb,
        "Site",
        lambda lang=None, *a, **k: en_site if lang == "en" else zh_site,
    )
    ts.main()
    assert wiki["texts"]["小说:45卷"].count("Tab/LN") == 1
    assert wiki["texts"]["小说:45卷"] == zh_texts["小说:45卷"]


def test_do_mount_recognizes_prefixed_forms_and_keeps_comment_guard(monkeypatch):
    for call in (
        "{{Template:Tab/LN}}",
        "{{模板:Tab/LN}}",
        "{{ template: Tab/LN |a=1}}",
    ):
        src = f"{{{{Init}}}}\n{call}\n正文\n"
        wiki, site = _install_fake_wiki(monkeypatch, {"小说:1卷": src})
        assert ts.do_mount(site, "小说:1卷", ["LN"], True) is None
        assert wiki["saves"] == []
        assert wiki["texts"]["小说:1卷"] == src
    # 注释与 nowiki 内的 Tab 不算已挂
    commented = (
        "{{Init}}\n<!-- {{Template:Tab/LN}} -->\n<nowiki>{{模板:Tab/LN}}</nowiki>\n"
    )
    wiki, site = _install_fake_wiki(monkeypatch, {"小说:2卷": commented})
    assert ts.do_mount(site, "小说:2卷", ["LN"], True) is None
    assert len(wiki["saves"]) == 1
    assert wiki["texts"]["小说:2卷"].count("{{Tab/LN}}") == 1


def test_activate_placeholders_skips_already_live_and_duplicate_final():
    src = (
        "{{Tab\n"
        "|[[小说:1卷|1]]\n"
        "<!--|[[小说:1卷旧|1]]-->\n"
        "<!--|[[小说:2卷旧|2]]-->\n"
        "<!--暂未搬运--><!--|[[小说:2卷|2]]-->\n"
        "<!--|[[小说:3卷|3]]-->\n"
        "}}"
    )
    live = {
        "小说:1卷旧": "小说:1卷",
        "小说:2卷旧": "小说:2卷",
        "小说:2卷": "小说:2卷",
        "小说:3卷": "小说:3卷",
    }
    out, activated = ts.activate_placeholders(src, live)
    live_lines = [line for line in out.splitlines() if line.startswith("|[[")]
    assert live_lines.count("|[[小说:1卷|1]]") == 1
    assert sum("[[小说:2卷" in line for line in live_lines) == 1
    assert "|[[小说:3卷|3]]" in live_lines
    assert activated.count("小说:2卷") == 1 and "小说:1卷" not in activated
    assert len(activated) == 2


def test_main_placeholder_redirect_dedup_converges_without_fake_leftover(monkeypatch):
    ex_src = (
        "{{Tab\n"
        "|[[小说:44卷|44]]\n"
        "<!--|[[小说:45卷旧|45a]]-->\n"
        "<!--|[[小说:45卷|45b]]-->\n"
        "}}"
    )
    zh_texts = {
        "小说:44卷": "{{Init}}\n{{Tab/Ex}}\n正文",
        "小说:45卷": "正文",
        "Template:Tab/Ex": ex_src,
    }
    wiki, zh_site = _install_fake_wiki(
        monkeypatch, zh_texts, redirs={"小说:45卷旧": "小说:45卷"}
    )
    en_site = FakeSite({})
    monkeypatch.setattr(
        ts.pwb,
        "Site",
        lambda lang=None, *a, **k: en_site if lang == "en" else zh_site,
    )
    ts.main()
    saved_ex = wiki["texts"]["Template:Tab/Ex"]
    assert (
        sum(1 for line in saved_ex.splitlines() if line.startswith("|[[小说:45卷")) == 1
    )
    assert sum(1 for t, _ in wiki["saves"] if t == "Template:Tab/Ex") == 1
    report = wiki["texts"][ts.REPORT_PAGE]
    assert "待激活占位目标" not in report and "小说:45卷" not in report
    assert "=== 未覆盖与未写入遗留 ===\n（无）" in report

    # 已有活条目 + 同目标重定向注释占位的纯冗余模板：零保存、零假遗留
    ex2 = "{{Tab\n|[[小说:44卷|44]]\n|[[小说:45卷|45]]\n<!--|[[小说:45卷旧|45]]-->\n}}"
    wiki2, site2 = _install_fake_wiki(
        monkeypatch,
        {**zh_texts, "Template:Tab/Ex": ex2},
        redirs={"小说:45卷旧": "小说:45卷"},
    )
    wiki2["texts"][ts.REPORT_PAGE] = ts.build_report([], []).rstrip("\n")
    monkeypatch.setattr(
        ts.pwb,
        "Site",
        lambda lang=None, _s=site2, **k: FakeSite({}) if lang == "en" else _s,
    )
    ts.main()
    assert wiki2["saves"] == []


def test_mount_step_already_mounted_counts_zero_edits(monkeypatch):
    src = "{{Init}}\n{{Template:Tab/LN}}\n正文\n"
    wiki, site = _install_fake_wiki(monkeypatch, {"小说:45卷": src})
    pages = _pages(
        {"小说:44卷": {"LN"}, "小说:45卷": set()},
        {"小说:44卷": "Vol 44", "小说:45卷": "Vol 45"},
    )
    checks = [{"zh_target": "小说:44卷"}]
    leftovers, edits = ts.mount_step(
        {"小说:45卷": checks}, pages, {"LN": {"小说:44卷"}}, site, True
    )
    assert leftovers == [] and edits == 0 and wiki["saves"] == []


def test_append_step_duplicate_and_already_satisfied_count_real_edits(monkeypatch):
    wiki, site = _install_fake_wiki(
        monkeypatch, {"Template:Tab/LN": LN_TAB, "小说:46卷": "正文"}
    )
    pages = _pages({"小说:45卷": {"LN"}}, {"小说:45卷": "Vol 45"})
    c = {
        "zh_page": "小说:45卷",
        "direction": "next",
        "en_target": "Vol 46",
        "zh_target": "小说:46卷",
    }
    tab_links = {"LN": {"小说:44卷", "小说:45卷"}}
    # 同轮两条相同候选：第一条实际写入，第二条经新鲜读取判已满足
    leftovers, edits, resolved = ts.append_step(
        [c, dict(c)], pages, tab_links, site, True
    )
    assert leftovers == [] and edits == 1 and "小说:46卷" in resolved
    assert len(wiki["saves"]) == 1

    wiki["saves"].clear()
    leftovers, edits, _ = ts.append_step([dict(c)], pages, tab_links, site, True)
    assert leftovers == [] and edits == 0 and wiki["saves"] == []

    # 只读轮：未写入新候选进遗留且 edits=0；已满足项不算遗留也不算编辑
    leftovers, edits, _ = ts.append_step([dict(c)], pages, tab_links, site, False)
    assert leftovers == [] and edits == 0 and wiki["saves"] == []
    c_new = dict(c, zh_target="小说:47卷", en_target="Vol 47")
    leftovers, edits, _ = ts.append_step([c, c_new], pages, tab_links, site, False)
    assert edits == 0 and len(leftovers) == 1 and "小说:47卷" in leftovers[0]
    assert wiki["saves"] == []

    wiki2, site2 = _install_fake_wiki(
        monkeypatch, {"Template:Tab/LN": LN_TAB}, simulate=True
    )
    leftovers, edits, _ = ts.append_step([c, c_new], pages, tab_links, site2, True)
    assert edits == 0 and len(leftovers) == 2 and wiki2["saves"] == []


def test_self_entry_step_stale_live_snapshot_already_in_template_zero_edits(
    monkeypatch,
):
    p = "小说:45卷"
    latest_src = "{{Tab\n|[[小说:44卷|44]]\n|[[小说:45卷|45]]\n}}"
    wiki, site = _install_fake_wiki(monkeypatch, {"Template:Tab/LN": latest_src})
    pages = _pages(
        {"小说:44卷": {"LN"}, p: {"LN"}},
        {"小说:44卷": "Vol 44", p: "Vol 45"},
    )
    stale_live = {"LN": {"小说:44卷"}}
    checks = [{"zh_page": p, "direction": "previous", "zh_target": "小说:44卷"}]
    leftovers, edits = ts.self_entry_step(pages, checks, stale_live, set(), site, True)
    assert leftovers == [] and edits == 0 and wiki["saves"] == []


def test_main_report_trailing_newline_stripped_by_server_no_resave(monkeypatch):
    zh_texts = {"小说:44卷": "{{Init}}\n正文"}
    wiki, zh_site = _install_fake_wiki(monkeypatch, zh_texts, simulate=False)
    en_site = FakeSite({})
    monkeypatch.setattr(
        ts.pwb,
        "Site",
        lambda lang=None, *a, **k: en_site if lang == "en" else zh_site,
    )
    expected = ts.build_report([], [])
    # MediaWiki 服务端存储剥掉末尾换行
    wiki["texts"][ts.REPORT_PAGE] = expected.rstrip("\n")
    orig_save = FakePage.save

    def mw_save(self, *a, **kw):
        orig_save(self, *a, **kw)
        self._wiki["texts"][self._title] = self._wiki["texts"][self._title].rstrip("\n")

    monkeypatch.setattr(FakePage, "save", mw_save)
    ts.main()
    assert wiki["saves"] == []


def test_live_redirect_alias_blocks_activation_in_its_own_tab(monkeypatch):
    duplicate = "{{Tab\n|[[旧名|1]]\n<!--|[[新名|1]]-->\n}}"
    missing = "{{Tab\n<!--|[[新名|1]]-->\n}}"
    sources = {"Template:Tab/A": duplicate, "Template:Tab/B": missing}
    wiki, zh = _install_fake_wiki(
        monkeypatch, sources | {"新名": "正文"}, {"旧名": "新名"}
    )
    assert ts.activatable_targets({"A": duplicate}, {"新名": {}}, zh) == {}
    edits, resolved, pending = ts._activate_round(sources, {"新名": {}}, zh, True)
    assert (edits, resolved, pending) == (1, {"新名"}, [])
    assert wiki["texts"]["Template:Tab/A"] == duplicate
    assert "\n|[[新名|1]]\n" in wiki["texts"]["Template:Tab/B"]


def test_insert_entry_target_only_in_noinclude_or_note_not_duplicate():
    # 目标只在 <noinclude> 或普通说明注释里：不是占位、不算已插入，可在活跃块正常补条目
    for extra in (
        "\n<noinclude>[[小说:45卷]]</noinclude>",
        "\n<!--说明 [[小说:45卷]]-->",
    ):
        src = "{{Tab\n|[[小说:44卷|44]]\n}}" + extra
        out = ts.insert_entry(src, "小说:44卷", "小说:45卷", "next")
        assert out is not None
        assert "|[[小说:44卷|44]]\n|[[小说:45卷|45]]\n}}" in out
        assert extra in out


def test_insert_entry_noinclude_anchor_and_onlyinclude_scope():
    # 锚只在 <noinclude> 内：不作为插入锚点，不向 noinclude 内写条目
    src_no = (
        "{{Tab\n|[[小说:43卷|43]]\n<noinclude>\n|[[小说:44卷|44]]\n</noinclude>\n}}"
    )
    assert ts.insert_entry(src_no, "小说:44卷", "小说:45卷", "next") is None

    # 有 <onlyinclude> 时：outside 的 {{Tab}} 块和锚不算转置，插入落在 onlyinclude 体内
    src_only = (
        "<onlyinclude>{{Tab\n|[[小说:44卷|44]]\n}}</onlyinclude>\n"
        "{{Tab\n|[[小说:44卷|44]]\n}}"
    )
    out = ts.insert_entry(src_only, "小说:44卷", "小说:45卷", "next")
    assert out is not None
    inside, outside = out.split("</onlyinclude>")
    assert "|[[小说:45卷|45]]" in inside
    assert "|[[小说:45卷|45]]" not in outside

    # <includeonly> 内的锚会转置，可正常作为插入锚
    src_inc = "<includeonly>{{Tab\n|[[小说:44卷|44]]\n}}</includeonly>"
    out_inc = ts.insert_entry(src_inc, "小说:44卷", "小说:45卷", "next")
    assert out_inc is not None and "|[[小说:45卷|45]]" in out_inc


def test_activate_placeholders_respect_noinclude_and_onlyinclude():
    src = (
        "<onlyinclude>{{Tab\n|[[小说:1卷|1]]\n<!--|[[小说:2卷|2]]-->\n}}</onlyinclude>\n"
        "<noinclude><!--|[[小说:8卷|8]]--></noinclude>\n"
        "<!--|[[小说:9卷|9]]-->\n"
    )
    live = {f"小说:{n}卷": f"小说:{n}卷" for n in (2, 8, 9)}
    out, activated = ts.activate_placeholders(src, live)
    assert activated == ["小说:2卷"]
    assert "|[[小说:2卷|2]]" in out.split("</onlyinclude>")[0]
    assert "<noinclude><!--|[[小说:8卷|8]]--></noinclude>" in out
    assert "\n<!--|[[小说:9卷|9]]-->\n" in out

    # includeonly 内的占位会转置，允许激活
    inc_src = "<includeonly>{{Tab\n<!--|[[小说:2卷|2]]-->\n}}</includeonly>"
    out_inc, act_inc = ts.activate_placeholders(inc_src, live)
    assert act_inc == ["小说:2卷"] and "|[[小说:2卷|2]]" in out_inc


def test_activatable_targets_skip_noinclude_and_onlyinclude_outside(monkeypatch):
    src = (
        "<onlyinclude>{{Tab\n<!--|[[小说:2卷|2]]-->\n}}</onlyinclude>\n"
        "<noinclude><!--|[[小说:8卷|8]]--></noinclude>\n"
        "<!--|[[小说:9卷|9]]-->\n"
    )
    texts = {f"小说:{n}卷": "正文" for n in (2, 8, 9)} | {"Template:Tab/Ex": src}
    _, site = _install_fake_wiki(monkeypatch, texts)
    pages = {f"小说:{n}卷": {"en": "", "tabs": set()} for n in (2, 8, 9)}
    assert ts.activatable_targets({"Template:Tab/Ex": src}, pages, site) == {
        "小说:2卷": "小说:2卷"
    }
