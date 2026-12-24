"""src/scripts/re0_fixing_redirects.py 的测试（不触碰 wiki）。"""

import re
from types import SimpleNamespace
from typing import ClassVar

from repo_loader import load_module

fr = load_module("re0_fixing_redirects", "src/scripts/re0_fixing_redirects.py")


class FakeNamespaces:
    @staticmethod
    def lookup_name(name):
        return name in ("category", "分类", "file", "文件", "media") or None

    def __getitem__(self, ns_id):
        names = {
            -2: ("Media", None, []),
            6: ("File", None, ["Image"]),
            14: ("Category", "分类", []),
        }[ns_id]
        return SimpleNamespace(
            canonical_name=names[0], custom_name=names[1], aliases=names[2]
        )


class FakeFamily:
    langs: ClassVar[dict] = {"zh": None, "en": None, "de": None}


class FakeSite:
    """只提供 rewrite_links/is_interwiki 需要的属性，不触网。"""

    code = "zh"
    namespaces = FakeNamespaces()
    family = FakeFamily()
    siteinfo: ClassVar[dict] = {
        "interwikimap": [{"prefix": "wikipedia"}, {"prefix": "wp"}]
    }

    def __init__(self, trail=""):
        self._trail = trail

    def linktrail(self):
        return self._trail


SITE = FakeSite()
SKIP = {"category", "分类", "file", "文件", "media"}
RMAP = {"A": ("B", None)}


def rewrite(text, rmap=RMAP, site=SITE):
    return fr.rewrite_links(text, rmap, site, SKIP)


# region resolve_chains
def test_chain_plain():
    assert fr.resolve_chains({"A": ("B", None)}) == {"A": ("B", None)}


def test_chain_transitive():
    raw = {"A": ("B", None), "B": ("C", None)}
    assert fr.resolve_chains(raw) == {"A": ("C", None), "B": ("C", None)}


def test_chain_cycle_dropped():
    raw = {"A": ("B", None), "B": ("A", None)}
    assert fr.resolve_chains(raw) == {}


def test_chain_self_loop_dropped():
    assert fr.resolve_chains({"A": ("A", None)}) == {}


def test_chain_first_fragment_wins():
    raw = {"A": ("B", "f1"), "B": ("C", "f2")}
    assert fr.resolve_chains(raw)["A"] == ("C", "f1")


# endregion


# region normalize
def test_normalize():
    assert fr.normalize("_a_b_ ") == "A b"


# endregion


# region is_interwiki
def test_is_interwiki_foreign_language():
    assert fr.is_interwiki(SITE, "en:Foo") is True


def test_is_interwiki_same_language_is_local():
    assert fr.is_interwiki(SITE, "zh:Foo") is False


def test_is_interwiki_interwiki_map_prefix():
    assert fr.is_interwiki(SITE, "wikipedia:zh:Foo") is True
    assert fr.is_interwiki(SITE, "wp:Foo") is True


def test_is_interwiki_namespace_is_local():
    assert fr.is_interwiki(SITE, "分类:Foo") is False


def test_is_interwiki_pseudo_prefix_is_local():
    assert fr.is_interwiki(SITE, "角色:Foo") is False


def test_is_interwiki_plain_title():
    assert fr.is_interwiki(SITE, "Foo") is False


def test_is_interwiki_leading_colon():
    assert fr.is_interwiki(SITE, ":en:Foo") is True


# endregion


# region rewrite_links
def test_plain_link_gets_label():
    assert rewrite("[[A]]") == ("[[B|A]]", [("[[A]]", "[[B|A]]")])


def test_piped_label_preserved():
    assert rewrite("[[甲|显示]]", {"甲": ("乙", None)}) == (
        "[[乙|显示]]",
        [("[[甲|显示]]", "[[乙|显示]]")],
    )


def test_lowercase_label_lowercases_latin_target():
    """上游首字母规则：显示文本非大写开头时目标首字母小写（对中文无影响，
    拉丁目标依赖首字母大小写不敏感）。"""
    assert rewrite("[[A|显示]]") == ("[[b|显示]]", [("[[A|显示]]", "[[b|显示]]")])


def test_section_preserved():
    assert rewrite("[[A#节]]") == ("[[B#节|A]]", [("[[A#节]]", "[[B#节|A]]")])


def test_target_fragment_inherited():
    new, _ = rewrite("[[A]]", {"A": ("B", "锚")})
    assert new == "[[B#锚|A]]"


def test_double_section_skipped():
    assert rewrite("[[A#节]]", {"A": ("B", "锚")}) == ("[[A#节]]", [])


def test_identity_collapse():
    """链接文本与最终目标相同（大小写差异）时归并为裸链接。"""
    assert rewrite("[[a]]", {"A": ("A", None)})[0] == "[[a]]"


def test_interwiki_skipped():
    assert rewrite("[[en:A]]", {"En:A": ("B", None)}) == ("[[en:A]]", [])


def test_category_without_colon_skipped():
    assert rewrite("[[分类:A]]", {"分类:A": ("分类:B", None)}) == ("[[分类:A]]", [])


def test_category_with_colon_rewritten_and_colon_kept():
    new, _ = rewrite("[[:分类:A]]", {"分类:A": ("分类:B", None)})
    assert new == "[[:分类:B|分类:A]]"


def test_pseudo_namespace_treated_as_plain_link():
    """伪命名空间前缀（角色: 等）不是真实命名空间，照常规则改写。"""
    new, _ = rewrite("[[角色:A]]", {"角色:A": ("角色:B", None)})
    assert new == "[[角色:B|角色:A]]"


def test_disabled_area_untouched():
    assert rewrite("<nowiki>[[A]]</nowiki>") == ("<nowiki>[[A]]</nowiki>", [])
    assert rewrite("<!-- [[A]] -->") == ("<!-- [[A]] -->", [])


def test_surrounding_text_and_multiple_links():
    new, changes = rewrite("x[[子]]y[[子|丙]]z", {"子": ("终", None)})
    assert new == "x[[终|子]]y[[终|丙]]z"
    assert len(changes) == 2


def test_no_match_returns_original():
    assert rewrite("[[C]]") == ("[[C]]", [])


def test_linktrail_merge():
    """链接尾字符可并入时用裸链接形式（英文 trail 才可能有，中文 trail 为空）。"""
    site = FakeSite(trail="[a-z]*")
    new, _ = rewrite("[[Apple]]s", {"Apple": ("Apple juice", None)}, site)
    assert new == "[[Apple juice|Apples]]"  # 目标更长，只能管道形式


# endregion


# region 跨命名空间前导冒号与禁用区
def test_text_link_to_category_or_file_target_gets_colon():
    assert rewrite("[[A]]", {"A": ("Category:B", None)})[0] == "[[:Category:B|A]]"
    assert rewrite("[[A]]", {"A": ("File:B.png", None)})[0] == "[[:File:B.png|A]]"
    assert rewrite("[[A|查看]]", {"A": ("分类:B", None)})[0] == "[[:分类:B|查看]]"
    assert rewrite("[[A|文件:B.png]]", {"A": ("文件:B.png", None)})[0] == (
        "[[:文件:B.png]]"
    )


def test_bare_file_or_category_membership_still_skipped():
    assert rewrite("[[Category:A]]", {"Category:A": ("Category:B", None)}) == (
        "[[Category:A]]",
        [],
    )
    assert rewrite("[[File:A.png]]", {"File:A.png": ("File:B.png", None)}) == (
        "[[File:A.png]]",
        [],
    )


def test_leading_colon_kept_for_category_file_links():
    assert rewrite("[[:File:A.png]]", {"File:A.png": ("File:B.png", None)})[0] == (
        "[[:File:B.png|File:A.png]]"
    )
    assert rewrite("[[:分类:A]]", {"分类:A": ("分类:B", None)})[0] == (
        "[[:分类:B|分类:A]]"
    )


def test_pre_source_syntaxhighlight_links_untouched():
    for tag in ("pre", "source", "syntaxhighlight"):
        text = f"<{tag}>[[A]]</{tag}>"
        assert rewrite(text) == (text, [])


# endregion


# region __main__ 写入基线与模拟
class _FakeFRRedirectPage:
    def __init__(self, site, title, text):
        self.site = site
        self._title = title
        self.text = text

    def title(self):
        return self._title


class _FakeFRContentPage:
    def __init__(self, title, text, revid, site=None):
        self.site = site
        self._title = title
        self.text = text
        self.latest_revision = SimpleNamespace(revid=revid)
        self.latest_revision_id = revid
        self.saves = []
        self.fail_conflict = False

    def title(self):
        return self._title

    def save(self, **kwargs):
        if self.fail_conflict:
            import pywikibot.exceptions

            raise pywikibot.exceptions.EditConflictError(0)
        self.saves.append((self.text, kwargs))


class _MainFRSite(FakeSite):
    def __init__(self):
        super().__init__()
        self.redirect_regex = re.compile(r"#REDIRECT\s*\[\[([^\]]+)\]\]", re.IGNORECASE)

    def allpages(self, **kwargs):
        return [_FakeFRRedirectPage(self, "A", "#REDIRECT [[B]]")]


def _run_fr_main(monkeypatch, pages, simulate=False):
    site = _MainFRSite()
    for page in pages:
        if page.site is None:
            page.site = site

    class FakeFactory:
        def handle_args(self, args):
            return []

        def getCombinedGenerator(self, *args, **kwargs):
            return iter(pages)

    infos = []
    monkeypatch.setattr(fr, "GeneratorFactory", FakeFactory)
    monkeypatch.setattr(fr, "script_args", lambda factory: False)
    monkeypatch.setattr(fr, "zh_site", lambda: site)
    monkeypatch.setattr(fr.pwb, "info", lambda *a, **k: infos.append(a))
    monkeypatch.setattr(fr.pwb, "warning", lambda *a, **k: None)
    monkeypatch.setattr(fr.config, "simulate", simulate)
    fr.main()
    return infos


def test_fixing_redirects_binds_baserevid_and_survives_conflict(monkeypatch):
    p1 = _FakeFRContentPage("P1", "[[A]]", 101)
    p1.fail_conflict = True
    p2 = _FakeFRContentPage("P2", "[[A]]", 202)
    _run_fr_main(monkeypatch, [p1, p2], simulate=False)
    assert p1.saves == []
    assert len(p2.saves) == 1
    assert p2.saves[0][1].get("baserevid") == 202


def test_fixing_redirects_simulate_never_saves(monkeypatch):
    p1 = _FakeFRContentPage("P1", "[[A]]", 101)
    infos = _run_fr_main(monkeypatch, [p1], simulate=True)
    assert p1.saves == []
    assert infos  # 干跑仍输出变更日志


def test_fixing_redirects_filters_foreign_generator_pages(monkeypatch):
    foreign = _FakeFRContentPage("Other", "[[A]]", 101, site=object())
    local = _FakeFRContentPage("Local", "[[A]]", 102)
    _run_fr_main(monkeypatch, [foreign, local])
    assert not foreign.saves and foreign.text == "[[A]]"
    assert len(local.saves) == 1


def test_fixing_redirects_ignores_site_js_not_messages(monkeypatch):
    script = _FakeFRContentPage("MediaWiki:Common.js", "// [[A]]", 101)
    message = _FakeFRContentPage("MediaWiki:Sidebar", "[[A]]", 102)
    _run_fr_main(monkeypatch, [script, message])
    assert not script.saves and script.text == "// [[A]]"
    assert len(message.saves) == 1
