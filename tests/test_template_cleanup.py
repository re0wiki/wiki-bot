"""R02：模板参数与导航模板清理的结构区间与入口对拍测试（离线）。"""

from copy import deepcopy
from unittest.mock import Mock

import pytest

import pywikibot as pwb
from pywikibot import fixes
from src.tools import llm_translate as lt
from src.tools.audit_translation_log import _load_replace_module

_replace_mod = _load_replace_module()


def run_replace_to_editpage(monkeypatch, fix_name, text, title="动画:测试"):
    """走真实 -fix: 参数构建与 ReplaceRobot.treat 路径，在 site.editpage 边界截获文本。"""
    rules, _ = _replace_mod._build_fix_set(
        fix_name, deepcopy(fixes.fixes[fix_name]), None
    )
    for rule in rules:
        rule.compile(False, 0)
    site = lt._zh_site()
    monkeypatch.setattr(site, "mediawiki_message", lambda key: ", ", raising=False)
    monkeypatch.setattr(pwb, "showDiff", lambda *a, **k: None)
    edits = []

    def fake_editpage(page, content, **kwargs):
        edits.append(content)

    monkeypatch.setattr(site, "editpage", fake_editpage, raising=False)
    bot = _replace_mod.ReplaceRobot(
        [], rules, site=site, summary="test%(description)s", always=True
    )
    page = Mock()
    page.text = text
    page.title = lambda *a, **kw: title
    page.site = site
    page.save.side_effect = lambda **kw: site.editpage(page, page.text, **kw)

    def fake_user_put(p, old_text, new_text, **kwargs):
        p.text = new_text
        p.save(summary=kwargs.get("summary"))

    bot.userPut = fake_user_put
    bot.treat(page)
    return (edits[0] if edits else text), edits


def apply_prepare_fix(fix_name, text):
    return lt.apply_fix(text, lt._uf().user_fixes[fix_name])


@pytest.mark.parametrize("entry", ["replace", "apply_fix", "convert_en_body"])
def test_para_multiline_next_reaches_consumers_intact(monkeypatch, entry):
    src = (
        "{{Infobox anime\n| name = X\n"
        "| next = {{Link\n| target = B\n}}\n"
        "| cover = X\n}}"
    )
    want = "{{Infobox anime\n| name = X\n| cover = X\n}}"
    if entry == "replace":
        out, edits = run_replace_to_editpage(monkeypatch, "para", src)
        assert edits == [want]
    elif entry == "apply_fix":
        out = apply_prepare_fix("para", src)
    else:
        out = lt.convert_en_body(src, "", {}, "动画:测试")
    assert out == want
    blocks = lt.find_infoboxes(out)
    assert len(blocks) == 1
    _, params, _ = lt.parse_params(out[blocks[0][0] : blocks[0][1]])
    assert [name for name, _ in params] == ["name", "cover"]
    # 幂等：二次处理后不再变化
    assert lt.convert_en_body(out, "", {}, "动画:测试") == want


def test_para_keep_and_interwiki_elsewhere_do_not_skip_page(monkeypatch):
    src = (
        "[[en:Anime]] 与 <!--as-is-->保留正文<!--/as-is-->。\n"
        "{{Infobox anime\n"
        "| image = [[en:Linked]]\n"
        "| next = [[B]]\n"
        "| cover = X\n}}\n"
    )
    replace_out, _ = run_replace_to_editpage(monkeypatch, "para", src)
    fix_out = apply_prepare_fix("para", src)
    assert replace_out == fix_out
    assert "| next =" not in fix_out
    assert "| cover = X" in fix_out
    assert "| image = [[en:Linked]]" in fix_out  # 非目标参数即使含 interwiki 也原样保留
    assert "[[en:Anime]]" in fix_out and "保留正文" in fix_out


@pytest.mark.parametrize(
    ("src", "want"),
    [
        ("{{Anime Navigation}}\n", ""),
        ("{{Anime Navigation}}", ""),
        (
            "{{Royal Selection Navbox\n| list = {{Link|a|b}}\n}}\n正文\n",
            "正文\n",
        ),
        (
            "{{LN Navigation}}{{Quote|保留引文}}\n",
            "{{Quote|保留引文}}\n",
        ),
        ("前文 {{Anime Navigation}} 后文", "前文  后文"),
        ("{{Template:Foo Navbox|a=1}}\n", ""),
    ],
)
@pytest.mark.parametrize("entry", ["replace", "apply_fix"])
def test_navbox_removes_real_navbox_templates(monkeypatch, entry, src, want):
    if entry == "replace":
        out, _ = run_replace_to_editpage(monkeypatch, "navbox", src)
    else:
        out = apply_prepare_fix("navbox", src)
    assert out == want


@pytest.mark.parametrize(
    "src",
    [
        "{{Note|See Navigation for details}}",
        "正文提到 Navigation 与 Navbox 关键词，不是模板。",
        "<nowiki>\n{{Anime Navigation}}\n</nowiki>\n",
        "<!--\n{{Anime Navigation}}\n-->\n",
        "<!--as-is-->{{Anime Navigation}}<!--/as-is-->",
        "{{Outer|{{Anime Navigation}}}}",  # 嵌套在其它模板内，不按页级导航剥离
    ],
)
@pytest.mark.parametrize("entry", ["replace", "apply_fix"])
def test_navbox_preserves_non_target_and_protected(monkeypatch, entry, src):
    if entry == "replace":
        out, edits = run_replace_to_editpage(monkeypatch, "navbox", src)
        assert edits == []
    else:
        out = apply_prepare_fix("navbox", src)
    assert out == src


def test_navbox_keep_and_interwiki_elsewhere_do_not_skip_page(monkeypatch):
    src = (
        "[[en:Some Page]]\n<!--as-is-->不动<!--/as-is-->\n"
        "{{Anime Navigation}}\n{{Note|Navigation}}\n正文\n"
    )
    want = (
        "[[en:Some Page]]\n<!--as-is-->不动<!--/as-is-->\n{{Note|Navigation}}\n正文\n"
    )
    replace_out, _ = run_replace_to_editpage(monkeypatch, "navbox", src)
    assert replace_out == want
    assert apply_prepare_fix("navbox", src) == want


def test_navbox_keeps_heading_and_surrounding_prose(monkeypatch):
    src = "前文。\n==Navigation==\n{{Anime Navigation}}\n{{Lugunica Navbox}}\n后文。\n"
    want = "前文。\n==Navigation==\n后文。\n"
    out, _ = run_replace_to_editpage(monkeypatch, "navbox", src)
    assert out == want
    assert apply_prepare_fix("navbox", src) == want


def test_navbox_inline_adjacent_keep_and_interwiki_not_skipped(monkeypatch):
    src = "<!--as-is-->保留块<!--/as-is--> {{Anime Navigation}} 与 [[en:X]] {{Foo Navbox}}\n"
    want = "<!--as-is-->保留块<!--/as-is-->  与 [[en:X]] \n"
    out, _ = run_replace_to_editpage(monkeypatch, "navbox", src)
    assert out == want
    assert apply_prepare_fix("navbox", src) == want


@pytest.mark.parametrize(
    "src",
    [
        "{{Infobox character\n| Romaji = Foo\n| name_ja_romaji = {{Bar\n| k = v\n}}\n| alias = A\n}}\n",
        "{{Infobox character\n| name_ja_romaji =\n| alias = A\n}}\n",
        "<nowiki>\n| name_ja_romaji = 原样\n</nowiki>\n{{Infobox character\n| name_ja_romaji = X}}",
        "<!--as-is-->\n| next = 保留\n<!--/as-is-->\n{{Infobox anime\n| next = {{A\n| b = 1\n}}\n| cover = C\n}}\n",
        "正文 [[en:Foo]] {{Infobox anime| cover = Y}}\n{{Infobox anime\n| previous = [[A]]\n| next = B\n}}\n",
        "{{Note|See Navigation for details}}\n{{Anime Navigation}}\n正文\n",
        "{{Infobox anime\n| next = foo\n  未包裹多行续行\n| cover = X\n}}\n",
    ],
)
def test_replace_and_prepare_entries_match(monkeypatch, src):
    para_replace, _ = run_replace_to_editpage(monkeypatch, "para", src)
    nav_replace, _ = run_replace_to_editpage(monkeypatch, "navbox", src)
    assert para_replace == apply_prepare_fix("para", src)
    assert nav_replace == apply_prepare_fix("navbox", src)


def test_convert_en_body_romaji_rename_multiline_and_heading_kept():
    body = (
        "{{Infobox character\n"
        "| Romaji = Pūka\n"
        "| next = {{Link\n| target = B\n}}\n"
        "| Cover = X.png\n}}\n"
        "==Synopsis==\n"
        "正文介绍。\n"
    )
    out = lt.convert_en_body(body, "", {}, "角色:测试")
    assert "name_ja_romaji" not in out and "Romaji" not in out
    assert "target" not in out and "previous" not in out
    assert "| cover = X.png" in out
    assert "== 梗概 ==" in out and "正文介绍。" in out
    blocks = lt.find_infoboxes(out)
    assert len(blocks) == 1
    _, params, _ = lt.parse_params(out[blocks[0][0] : blocks[0][1]])
    assert [name for name, _ in params] == ["cover"]
