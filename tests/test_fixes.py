"""user-fixes.py 的 fix 配置回归测试（离线）。

user-fixes.py 由 pwb/pywikibot/fixes.py 末尾 exec 进自己的 globals（同 re0_move
的加载路径），user_fixes 字典从 pywikibot.fixes 取。
"""

import pytest
import regex as re

from pywikibot import textlib
from pywikibot.fixes import user_fixes  # ty: ignore[unresolved-import]


def apply_fix(fix_name: str, text: str, exceptions: list[str | re.Pattern]) -> str:
    """复刻 replace.py 的应用路径：逐条替换 + inside-tags 豁免（base 为 nocase）。"""
    out = text
    for old, new in user_fixes[fix_name]["replacements"]:
        out = textlib.replaceExcept(
            out, re.compile(old, re.IGNORECASE), new, exceptions
        )
    return out


def test_date_fix_skips_gallery_filenames():
    """<gallery> 裸文件名与 [[File:]] 内的日期不是散文，不转换。

    实证 bug（2026-09-25）：`Monthly Comic Alive July 2026 Cover.png` 被
    Month YYYY 规则改成 `2026-07`，文件名与实际文件错位变红链。
    """
    inside = user_fixes["date"]["exceptions"]["inside-tags"]
    assert "gallery" in inside and "file" in inside
    # file/interwiki 的 regex 需 site 对象，离线行为测试只用 gallery
    text = "<gallery>\nMonthly Comic Alive July 2026 Cover.png\n</gallery>\n发售于 July 2026。"
    out = apply_fix("date", text, ["gallery"])
    assert "July 2026 Cover.png" in out  # gallery 内不动
    assert "发售于 2026-07。" in out  # 散文照常转换


def test_translation_skips_category_links():
    """分类名位置整体不归一：分类行归 re0_category 管理，软重定向目标同理。

    实证（2026-10，wiki 侧观测）：精灵→{{Seirei or Elf}} 命中 [[Category:精灵]]
    与 {{Category redirect|精灵}}（模板化分类名不登记成员、重定向失效），
    category sync 还原、cosmetic 再删，主空间 15 页三任务循环两天数百次编辑，
    分类空间 5 页丢失父分类行、2 个 en 名分类页重定向目标被模板化。
    """
    inside = user_fixes["translation"]["exceptions"]["inside"]
    exceptions = ["keep"] + [re.compile(p, re.IGNORECASE) for p in inside]
    text = (
        "他召唤了精灵。\n"
        "[[Category:精灵]]\n"
        "[[Category:精靈|排序键]]\n"
        "[[:Category:精灵|分类链接]]\n"
        "{{Category redirect|精灵}}\n"
    )
    out = apply_fix("translation", text, exceptions)
    assert "他召唤了{{Seirei or Elf}}。" in out  # 散文照常归一
    assert "[[Category:精灵]]" in out
    assert "[[Category:精靈|排序键]]" in out
    assert "[[:Category:精灵|分类链接]]" in out
    assert "{{Category redirect|精灵}}" in out


def test_translation_skips_filename_but_normalizes_caption():
    inside = user_fixes["translation"]["exceptions"]["inside"]
    exceptions = ["keep"] + [re.compile(p, re.IGNORECASE) for p in inside]
    text = (
        "<gallery>\n贝阿托莉丝.png|贝阿托莉丝微笑\n</gallery>\n"
        "[[File:贝阿托莉丝.png|贝阿托莉丝微笑]]\n"
        "贝阿托莉丝是角色。"
    )
    out = apply_fix("translation", text, exceptions)
    assert out.count("贝阿托莉丝.png") == 2
    assert out.count("碧翠丝微笑") == 2
    assert "碧翠丝是角色" in out


def test_translation_skips_category_whitespace_and_aliases():
    inside = user_fixes["translation"]["exceptions"]["inside"]
    exceptions = ["keep"] + [re.compile(p, re.IGNORECASE) for p in inside]
    text = (
        "[[ Category:精灵]]\n"
        "[[Category :精灵]]\n"
        "[[:分類:精靈]]\n"
        "{{ Category redirect |精灵}}\n"
    )
    assert apply_fix("translation", text, exceptions) == text


def apply_translation_fix(text: str) -> str:
    inside = user_fixes["translation"]["exceptions"]["inside"]
    exceptions = ["keep"] + [re.compile(p, re.IGNORECASE) for p in inside]
    return apply_fix("translation", text, exceptions)


def apply_anti_ve(text: str) -> str:
    fix = user_fixes["anti-ve"]
    exceptions = [tag for tag in fix["exceptions"]["inside-tags"] if tag != "interwiki"]
    exceptions += [
        re.compile(p, re.IGNORECASE) for p in fix["exceptions"].get("inside", [])
    ]
    out = text
    for old, new in fix["replacements"]:
        out = textlib.replaceExcept(
            out, re.compile(old, re.IGNORECASE), new, exceptions
        )
    return out


def test_anti_ve_protects_nested_tables_and_converts_outside():
    src = (
        '{| class="outer"\n'
        "| 外1<br>\n"
        '{| class="inner"\n'
        "| 内<br>\n"
        "|}\n"
        "| 外2<br>\n"
        "|}\n"
        "表外<br>正文\n"
    )
    assert apply_anti_ve(src) == (
        '{| class="outer"\n'
        "| 外1<br>\n"
        '{| class="inner"\n'
        "| 内<br>\n"
        "|}\n"
        "| 外2<br>\n"
        "|}\n"
        "表外\n\n正文\n"
    )


def test_anti_ve_fake_tables_in_comments_do_not_interfere():
    src = (
        "<!--\n{|\n-->\n"
        "注释外<br>\n"
        '{| class="outer"\n'
        "| <!-- |} --> 内1<br>\n"
        "| <!-- {| --> 内2<br>\n"
        "|}\n"
        "表后<br>\n"
        "<!-- {| -->\n"
        "尾注外<br>"
    )
    want = (
        "<!--\n{|\n-->\n"
        "注释外\n\n\n"
        '{| class="outer"\n'
        "| <!-- |} --> 内1<br>\n"
        "| <!-- {| --> 内2<br>\n"
        "|}\n"
        "表后\n\n\n"
        "<!-- {| -->\n"
        "尾注外\n\n"
    )
    assert apply_anti_ve(src) == want


def test_anti_ve_keeps_html_table_and_template_exceptions():
    src = (
        "<!-- <table> -->"
        '<table class="wikitable"><tr><td>a<br>b</td></tr></table>'
        "<br>{{Foo|a<br>b}}<br>"
    )
    assert apply_anti_ve(src) == (
        "<!-- <table> -->"
        '<table class="wikitable"><tr><td>a<br>b</td></tr></table>'
        "\n\n{{Foo|a<br>b}}\n\n"
    )


def test_translation_category_protects_only_first_complete_boundary():
    text = (
        "[[Category:精灵]] 他召唤了精灵 [[Category:精灵|贝阿托莉丝]] 贝阿托莉丝\n"
        "[[Category:精灵|{{Foo|贝阿托莉丝}}]] 精灵\n"
        "{{Category redirect|精灵}} 精灵 {{Category redirect|精靈}}\n"
        "{{Category redirect|{{Foo|精灵}} 精灵}} 精灵"
    )
    assert apply_translation_fix(text) == (
        "[[Category:精灵]] 他召唤了{{Seirei or Elf}} [[Category:精灵|贝阿托莉丝]] 碧翠丝\n"
        "[[Category:精灵|{{Foo|贝阿托莉丝}}]] {{Seirei or Elf}}\n"
        "{{Category redirect|精灵}} {{Seirei or Elf}} {{Category redirect|精靈}}\n"
        "{{Category redirect|{{Foo|精灵}} 精灵}} {{Seirei or Elf}}"
    )


@pytest.mark.parametrize(
    "template",
    [
        "{{Category_redirect|精灵}}",
        "{{Category_redirect|精靈}}",
        "{{category_redirect|精灵}}",
        "{{ Category_redirect | 精靈 }}",
        "{{Category redirect|精灵|sort}}",
    ],
)
def test_category_redirect_variants_keep_downstream_target(template):
    """下划线/空格/大小写形式的分类软重定向不得被插入模板，且分类程序读回原目标。"""
    from repo_loader import load_module

    cat = load_module("re0_category", "src/scripts/re0_category.py")
    out = apply_translation_fix(template + "\n裸 精靈 与 精灵。")
    assert template in out
    assert "裸 {{Seirei or Elf}} 与 {{Seirei or Elf}}。" in out

    _, redirects, _, _ = cat.claim_category_mappings({"Category:旧分类": out})
    target = redirects.get("Category:旧分类")
    m = cat.CAT_RD_RE.search(out)
    expected = "精靈" if "精靈" in template else "精灵"
    assert m is not None and m.group(1) == expected
    assert target == expected and "{{" not in target


@pytest.mark.parametrize(
    "word",
    [
        "禁書與謎之精靈",
        "精靈騎士",
        "精靈術",
        "契約精靈",
        "準精靈",
        "術語:精靈",
        "人工精靈",
        "自然精靈",
        "大精靈",
        "邪精靈",
        "微精靈",
    ],
)
def test_seirei_guard_contexts_expand_traditional(word):
    assert apply_translation_fix(word) == word
    assert apply_translation_fix("正文" + word + "正文") == "正文" + word + "正文"


def test_seirei_bare_traditional_and_positive_controls_convert():
    out = apply_translation_fix("精靈 正文精靈 [[凛果|凛果]] [[Category:精靈]]")
    assert (
        out
        == "{{Seirei or Elf}} 正文{{Seirei or Elf}} [[凛果|{{Ringa}}]] [[Category:精靈]]"
    )


def test_misc_and_date_protect_filename_targets_not_captions_or_prose():
    import importlib

    from src.tools.llm_translate import apply_fix as apply_fix_real

    ufx = importlib.import_module("pywikibot.fixes")
    misc = ufx.fixes["misc"]
    date = ufx.fixes["date"]

    text = (
        "<gallery>\n"
        "アル・テスト.png|说明 ・\n"
        "无扩展名贝阿托莉丝|图注\n"
        "</gallery>\n"
        "[[File:アル・テスト.png|thumb|说明 ・]]\n"
        "| image = 贝阿托莉丝.png\n"
        "| cover = Monthly Comic Alive July 2026 Cover.png\n"
        "散文 ・ “引号” 发售于 July 2026 或叫贝阿托莉丝。\n"
    )
    m_out = apply_fix_real(text, misc)
    assert "アル・テスト.png|说明 ·" in m_out
    assert "[[File:アル・テスト.png|thumb|说明 ·]]" in m_out
    assert "无扩展名贝阿托莉丝|图注" in m_out
    assert "「引号」" in m_out
    assert "散文 ·" in m_out

    d_out = apply_fix_real(m_out, date)
    assert "| cover = Monthly Comic Alive July 2026 Cover.png" in d_out
    assert "| image = 贝阿托莉丝.png" in d_out
    assert "散文 · 「引号」 发售于 2026-07 或叫贝阿托莉丝。" in d_out


def _run_replace_fix(monkeypatch, fix_name, text):
    from unittest.mock import Mock

    from test_fork_maintenance import replace_bot

    bot = replace_bot(monkeypatch, fix_name, always=True)
    state = {"text": text}
    calls = []

    def fake_user_put(page, old, new, **kwargs):
        calls.append((old, new))
        state["text"] = new
        return True

    monkeypatch.setattr(bot, "userPut", fake_user_put)
    bot.treat(Mock(title=Mock(return_value="角色:测试"), text=text))
    return state["text"], len(calls)


def test_isbn_fix_preserves_all_media_filenames_and_normalizes_prose(monkeypatch):
    text = (
        "<gallery>\n"
        "ISBN Number 1234.png|图注\n"
        "File:ISBN Number 1234.png\n"
        "</gallery>\n"
        "[[File:ISBN Number 1234.png|thumb|说明]]\n"
        "{{Infobox book\n| image = ISBN Number 1234.png\n}}\n"
        "正文引用 ISBN Number 1234 一次。\n"
    )
    out, n = _run_replace_fix(monkeypatch, "isbn", text)
    assert n == 1
    assert "ISBN Number 1234.png|图注" in out
    assert "File:ISBN Number 1234.png" in out
    assert "[[File:ISBN Number 1234.png|thumb|说明]]" in out
    assert "| image = ISBN Number 1234.png" in out
    assert "正文引用 ISBN 1234 一次。" in out
    out2, n2 = _run_replace_fix(monkeypatch, "isbn", out)
    assert out2 == out and n2 == 0


def test_only_merge_adjacent_reference_lists_preserving_groups(monkeypatch):
    grouped = '<references group="Note" />'
    both = f"== Note ==\n{grouped}\n\n== References ==\n<references />"
    want = f"== 注释 ==\n{grouped}\n<references />"
    assert _run_replace_fix(monkeypatch, "heading", both)[0] == want
    assert _run_replace_fix(monkeypatch, "heading", want) == (want, 0)
    protected = both.replace("References", "注释")
    for case in (
        protected.replace(grouped, grouped + "\n另有正文"),
        protected.replace('"Note"', '"other"'),
        "<nowiki>\n" + protected + "\n</nowiki>",
        "<!--as-is-->\n" + protected + "\n<!--/as-is-->",
    ):
        assert _run_replace_fix(monkeypatch, "heading", case)[0] == case


def test_season_labels_follow_season_titles(monkeypatch):
    src = "<tabber>Season 5=Season 5=正文</tabber>"
    out = _run_replace_fix(monkeypatch, "gallery", src)[0]
    assert out == "<tabber>第五季=Season 5=正文</tabber>"


def test_gallery_inline_tabber_label_preserves_file_and_body(monkeypatch):
    text = (
        "<tabber>Anime=<gallery>Anime=1.png|Anime=1</gallery>\n|-|Arc 2=图注</tabber>"
    )
    expected = (
        "<tabber>动画=<gallery>Anime=1.png|Anime=1</gallery>\n|-|第2章=图注</tabber>"
    )
    assert _run_replace_fix(monkeypatch, "gallery", text)[0] == expected
    assert _run_replace_fix(monkeypatch, "gallery", expected) == (expected, 0)


def test_gallery_fix_nested_labels_only_in_active_tabber_content(monkeypatch):
    protected = (
        "{{Note|{{#tag:tabber|Story=example}}}}"
        "<nowiki>{{!}}-{{!}}Others=example</nowiki>"
        "<!--{{!}}-{{!}}Anime=example-->"
        "{{#if:yes|{{!}}-{{!}}Manga=example}}"
        "[[A|{{!}}-{{!}}Story=link]]"
        "<Gallery>Anime=1.png|{{!}}-{{!}}Others=caption</Gallery>"
    )
    text = (
        "<tabber>Anime=\n{{#tag:tabber|\nSeason 1 =\n"
        "<gallery>Anime=1.png|{{!}}-{{!}}Manga=caption</gallery>\n"
        "{{!}}-{{!}} Arc 2=\n"
        + protected
        + "|class=Season 1=example}}\n|-|Others=body</tabber>\n"
        "{{!}}-{{!}}Season 1=prose"
    )
    expected = (
        text.replace("Anime=\n", "动画=\n")
        .replace("Season 1 =", "第一季 =")
        .replace("Arc 2=", "第2章=")
        .replace("Others=body", "其他=body")
    )
    assert _run_replace_fix(monkeypatch, "gallery", text) == (expected, 1)
    assert _run_replace_fix(monkeypatch, "gallery", expected) == (expected, 0)


def test_gallery_fix_translates_only_tabber_labels(monkeypatch):
    text = (
        "<tabber>\n"
        "Anime=\n"
        "<gallery>\n"
        "Anime=1.png|Anime=1\n"
        "</gallery>\n"
        "|-| Season 2 =\n"
        "普通.png|Manga=1\n"
        "</tabber>\n"
        "散文 Anime=1 与 Manga=2。\n"
    )
    out, n = _run_replace_fix(monkeypatch, "gallery", text)
    assert n >= 1
    assert "\n动画=\n" in out and "|-| 第二季 =" in out
    assert "Anime=1.png|Anime=1" in out
    assert "普通.png|Manga=1" in out
    assert "散文 Anime=1 与 Manga=2。" in out
    out2, n2 = _run_replace_fix(monkeypatch, "gallery", out)
    assert out2 == out and n2 == 0
