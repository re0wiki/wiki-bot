"""src/scripts/re0_gallery.py 的测试（不触碰 wiki、不触网）。"""

from collections import Counter
from types import SimpleNamespace

import pytest
from repo_loader import load_module

from src.tools.audit_translation_log import _build_replay

g = load_module("re0_gallery", "src/scripts/re0_gallery.py")
lt = load_module("llm_translate", "src/tools/llm_translate.py")


def test_counts_match_replaces_galleries_and_restores_templates():
    zh = "{{Infobox character}}\n<gallery>old1.png</gallery>\n<gallery>old2.png</gallery>\n[[Category:X]]"
    en = "{{Character}}\n<gallery>new1.png</gallery>\n<gallery>new2.png</gallery>\n[[Category:Y]]"
    res = g.merge_galleries(zh, en)
    assert res.text is not None and not res.is_tabber
    # zh 画廊被 en 覆盖、zh 模板原样保留、en 模板不混入
    assert "<gallery>new1.png</gallery>" in res.text
    assert "<gallery>new2.png</gallery>" in res.text
    assert "{{Infobox character}}" in res.text
    assert "{{Character}}" not in res.text
    assert "old1.png" not in res.text


def test_gallery_inside_zh_template_is_not_counted():
    """zh 模板里的 <gallery> 串在计数前已被模板备份剔除，不参与对齐。"""
    zh = "{{Note|<gallery>inner.png</gallery>}}\n<gallery>old.png</gallery>\n[[Category:X]]"
    en = "<gallery>new.png</gallery>\n[[Category:Y]]"
    res = g.merge_galleries(zh, en)
    assert res.text is not None
    assert "{{Note|<gallery>inner.png</gallery>}}" in res.text
    assert "<gallery>new.png</gallery>" in res.text
    assert "old.png" not in res.text


def test_local_gallery_does_not_shift_sync_or_lose_chinese_tabs():
    local = "<Gallery widths=180>\n本地背景.png\n</Gallery>"
    zh = (
        "<tabber>背景=<gallery>A.png</gallery>\n"
        f"{local}\n|-|其他=<gallery>B.png</gallery></tabber>"
    )
    en = (
        "<tabber>Backgrounds=<gallery>A.png\nNew.png</gallery>\n"
        "|-|Misc=<gallery>Updated.png</gallery></tabber>"
    )
    expected = zh.replace("A.png", "A.png\nNew.png").replace("B.png", "Updated.png")
    assert g.merge_galleries(zh, en) == (expected, False, "")
    assert g.merge_galleries(expected, en).text == expected


def test_tabber_fallback_must_not_replace_local_gallery():
    zh = "<tabber>背景=<gallery>A.png</gallery><Gallery>Local.png</Gallery></tabber>"
    en = "<tabber>A=<gallery>A.png</gallery>|-|B=<gallery>B.png</gallery></tabber>"
    result = g.merge_galleries(zh, en)
    assert result.text is None and "本地保留图库" in result.message
    # 本地图库在分栏外，不妨碍同步真正新增的分栏。
    local = "<Gallery>Local.png</Gallery>"
    result = g.merge_galleries(zh.replace(local, "") + local, en)
    assert result.is_tabber and result.text == en + local


def test_mixed_case_closing_tag_cannot_absorb_the_next_gallery():
    zh = "<gallery>Local.png</Gallery>\n<gallery>Old.png</gallery>"
    en = "<gallery>New.png</gallery>"
    assert g.merge_galleries(zh, en).text == zh.replace("Old.png", "New.png")


def test_count_mismatch_recovers_via_tabber_block():
    """数量不一致且两侧各有一个 tabber 块时，整块同步 en 的 tabber。"""
    zh = (
        "{{Init}}\n{{To do}}\n<center><tabber>\n动画=\n<gallery>old.png</gallery>\n"
        "</tabber></center>\n[[en:X/Image Gallery]]\n[[Category:X]]"
    )
    en = (
        "{{Parent Tab}}\n<center><tabber>\nAnime=\n<gallery>new1.png</gallery>\n"
        "{{!}}-{{!}}\nSeason 2=\n<gallery>new2.png</gallery>\n"
        "</tabber></center>\n[[Category:Y]]"
    )
    res = g.merge_galleries(zh, en)
    assert res.text is not None and res.is_tabber
    assert "<gallery>new1.png</gallery>" in res.text
    assert "<gallery>new2.png</gallery>" in res.text
    # 块外内容原样保留：zh 页首模板、跨语言链接、分类；en 页首模板不混入
    assert "{{Init}}" in res.text and "{{To do}}" in res.text
    assert "{{Parent Tab" not in res.text
    assert "[[en:X/Image Gallery]]" in res.text
    assert "[[Category:X]]" in res.text


def test_tabber_sync_preserves_preamble_templates_any_order():
    """回归：页首模板无论顺序都不被 tabber 同步吞掉。

    2026-05-26 角色:夏乌拉/图库事故：页首为 {{To do}}+{{Init}} 顺序时，
    旧 PAGE_REGEX 从第一个 }} 起替换整段，把 {{Init}} 静默删掉。
    """
    zh = (
        "{{To do}}\n{{Init}}\n<center><tabber>\n<gallery>old.png</gallery>\n"
        "</tabber></center>\n[[en:X/Image Gallery]]"
    )
    en = (
        "{{Parent Tab}}\n<center><tabber>\n<gallery>new1.png</gallery>\n"
        "<gallery>new2.png</gallery>\n</tabber></center>\n[[Category:Y]]"
    )
    res = g.merge_galleries(zh, en)
    assert res.text is not None and res.is_tabber
    assert res.text.startswith("{{To do}}\n{{Init}}\n")


def test_count_mismatch_bad_format_returns_none():
    """tabber 块数不为 1（无 tabber 结构）时无法整块同步，报错返回 None。"""
    zh = "<gallery>old.png</gallery>"
    en = "<gallery>new1.png</gallery>\n<gallery>new2.png</gallery>"
    res = g.merge_galleries(zh, en)
    assert res.text is None and not res.is_tabber
    assert "分栏结构" in res.message


def test_count_mismatch_tabber_still_mismatch_returns_none():
    """整块同步后数量仍不一致（en 块外还有画廊），报错返回 None。"""
    zh = "{{Tab}}\n<tabber>\n<gallery>old.png</gallery>\n</tabber>\n[[Category:X]]"
    en = (
        "{{Tab}}\n<tabber>\n<gallery>new1.png</gallery>\n<gallery>new2.png</gallery>\n"
        "</tabber>\n[[Category:Y]]\n<gallery>new3.png</gallery>"
    )
    res = g.merge_galleries(zh, en)
    assert res.text is None and res.is_tabber
    assert "图库数仍不一致" in res.message


# region find_en_title
def test_find_en_title_basic():
    assert (
        g.find_en_title("正文\n[[en:Rem/Image Gallery]]\n[[de:...]]")
        == "Rem/Image Gallery"
    )


def test_find_en_title_with_pipe_and_section():
    assert g.find_en_title("[[en:Rem#sec|label]]") == "Rem"


def test_find_en_title_none_when_absent():
    assert g.find_en_title("[[es:Rem]]") is None


def test_find_en_title_ignores_inline_colon_link():
    """[[:en:X]] 是内联跨站链接，不是语言链接。"""
    assert g.find_en_title("参见[[:en:Rem]]") is None


def test_find_en_title_ignores_empty_target():
    """首页的 [[en:]] 空目标特例不匹配。"""
    assert g.find_en_title("[[en:]]") is None


def test_find_en_title_takes_first():
    assert g.find_en_title("[[en:A]]\n[[en:B]]") == "A"


def test_find_en_title_ignores_comments_and_nowiki():
    assert g.find_en_title("<!-- [[en:Hidden]] -->\n[[en:Real]]") == "Real"
    assert g.find_en_title("<nowiki>[[en:Nowiki]]</nowiki>") is None
    assert g.find_en_title("<!-- [[en:Hidden]] -->") is None


# endregion


# region merge_galleries 模板保留与禁用区
def test_template_inside_gallery_does_not_displace_external_template():
    zh = "{{Init}}\n<gallery>{{Ruby|示例|text}}说明\nold.png</gallery>\n{{注释列表}}"
    en = "{{Parent Tab}}\n<gallery>new.png</gallery>\n[[Category:Y]]"
    res = g.merge_galleries(zh, en)
    assert res.text == "{{Init}}\n<gallery>new.png</gallery>\n{{注释列表}}"


def test_en_template_inside_gallery_is_preserved():
    zh = "<gallery>old.png</gallery>"
    en = "<gallery>new.png|{{Ruby|示例|text}}</gallery>"
    res = g.merge_galleries(zh, en)
    assert res.text == en


def test_commented_and_nowiki_galleries_not_counted():
    zh = (
        "<!-- <gallery>ghost.png</gallery> -->\n"
        "<nowiki><gallery>nowiki.png</gallery></nowiki>\n"
        "<gallery>old.png</gallery>\n{{注释列表}}"
    )
    en = "<gallery>new.png</gallery>"
    res = g.merge_galleries(zh, en)
    assert res.text is not None
    assert "<gallery>new.png</gallery>" in res.text
    assert "old.png" not in res.text
    assert "<!-- <gallery>ghost.png</gallery> -->" in res.text
    assert "<nowiki><gallery>nowiki.png</gallery></nowiki>" in res.text
    assert res.text.endswith("{{注释列表}}")


def test_galleries_inside_parser_functions_not_counted_or_replaced():
    """不把普通解析函数或外层分栏以外的 #tag 调用当作嵌套分栏。"""
    zh = (
        "{{#if:yes|<gallery>KEEP</gallery>}}\n"
        "{{#tag:tabber|A=<gallery>TABKEEP</gallery>}}\n"
        "<gallery>old.png</gallery>\n"
        "{{注释列表}}"
    )
    en = (
        "{{#if:yes|<gallery>ENKEEP</gallery>}}\n"
        "{{#tag:tabber|A=<gallery>ENTAB</gallery>}}\n"
        "<gallery>new.png</gallery>"
    )
    res = g.merge_galleries(zh, en)
    assert res.text is not None and not res.is_tabber
    assert "{{#if:yes|<gallery>KEEP</gallery>}}" in res.text
    assert "{{#tag:tabber|A=<gallery>TABKEEP</gallery>}}" in res.text
    assert "ENKEEP" not in res.text and "ENTAB" not in res.text
    assert "<gallery>new.png</gallery>" in res.text
    assert "old.png" not in res.text
    assert res.text.endswith("{{注释列表}}")


def test_nested_tabbers_only_sync_their_content_not_templates_or_attributes():
    protected = (
        "{{Note|{{#tag:tabber|Anime=<gallery>note.png</gallery>}}}}"
        "{{#if:yes|<gallery>if.png</gallery>}}"
        "{{#tag:ref|<gallery>ref.png</gallery>}}"
        "{{{param|<gallery>param.png</gallery>}}}"
    )
    zh = (
        "<tabber>动画=\n"
        "{{#tag:tabber|第一季=<gallery>old.png</gallery>"
        "{{!}}-{{!}}第二季=<gallery>B.png</gallery>"
        + protected
        + "|class=<gallery>attr.png</gallery>}}\n"
        "|-|其他=<gallery>C.png</gallery></tabber>"
    )
    en = (
        "<tabber>Anime=<gallery>new.png</gallery>"
        "|-|Other={{#tag:tabber|B=<gallery>B2.png</gallery>"
        "{{!}}-{{!}}C=<gallery>C2.png</gallery>}}</tabber>"
    )
    expected = (
        zh.replace("old.png", "new.png")
        .replace("B.png", "B2.png")
        .replace("C.png", "C2.png")
    )
    assert g.merge_galleries(zh, en) == (expected, False, "")


def test_galleries_in_deeply_nested_templates_protected():
    """多层嵌套模板及其参数里的画廊不被替换，外部正常画廊仍同步。"""
    inner = "{{Note|{{B|{{C|abc}}}}|<gallery>KEEP</gallery>}}"
    pf_inner = f"{{{{#if:yes|{inner}}}}}"
    zh = f"{inner}\n{pf_inner}\n<gallery>old.png</gallery>\n<gallery>{{{{Ruby|示例|text}}}}</gallery>"
    en = "<gallery>new1.png</gallery>\n<gallery>new2.png</gallery>"
    res = g.merge_galleries(zh, en)
    assert res.text is not None and not res.is_tabber
    assert inner in res.text
    assert pf_inner in res.text
    assert "<gallery>new1.png</gallery>" in res.text
    assert "<gallery>new2.png</gallery>" in res.text
    assert "old.png" not in res.text


# endregion


# region GalleryBot 写入基线与模拟
class _FakeZhPage:
    def __init__(self, text, revid=777, title="菜月·昴/图库", ns=0, redirect=False):
        self._title = title
        self._ns = ns
        self._redirect = redirect
        self.text = text
        self.site = lt._zh_site()
        self.latest_revision = SimpleNamespace(revid=revid)
        self.latest_revision_id = revid
        self.saves = []

    def title(self):
        return self._title

    def namespace(self):
        return self._ns

    def isRedirectPage(self):
        return self._redirect

    def save(self, **kwargs):
        self.saves.append(kwargs)


def _run_treat(monkeypatch, page, en_text, simulate=False, en_missing=False):
    monkeypatch.setattr(g.pwb.config, "simulate", simulate)
    monkeypatch.setattr(
        g,
        "load_redirect_context",
        lambda site: ({}, {"file", "category"}),
        raising=False,
    )
    monkeypatch.setattr(g.pwb, "Site", lambda *a, **k: SimpleNamespace(code="en"))
    monkeypatch.setattr(
        g.pwb,
        "Page",
        lambda site, title: SimpleNamespace(title=lambda: title, text=en_text),
    )
    monkeypatch.setattr(
        g,
        "query_pages",
        lambda site, titles, **params: {
            t: (
                {"title": t, "missing": True}
                if en_missing
                else {
                    "title": t,
                    "revisions": [
                        {"revid": 1, "slots": {"main": {"content": en_text}}},
                    ],
                }
            )
            for t in titles
        },
        raising=False,
    )
    if not en_missing:
        monkeypatch.setattr(
            g,
            "page_text",
            lambda p: p["revisions"][0]["slots"]["main"]["content"],
            raising=False,
        )
    monkeypatch.setattr(
        g,
        "CosmeticChangesToolkit",
        lambda p, **kw: SimpleNamespace(change=lambda text: text),
    )
    monkeypatch.setattr(
        g.GalleryBot,
        "put_current",
        lambda self, text, **kwargs: (
            setattr(self.current_page, "text", text),
            self.current_page.save(**kwargs),
        )[1],
        raising=False,
    )
    bot = object.__new__(g.GalleryBot)
    bot._current_page = page
    bot.treat_page()
    return page.saves


def test_gallery_bot_save_binds_snapshot_baserevid(monkeypatch):
    page = _FakeZhPage("<gallery>old.png</gallery>\n[[en:Rem/Image Gallery]]")
    saves = _run_treat(monkeypatch, page, "<gallery>new.png</gallery>")
    assert len(saves) == 1
    assert saves[0].get("baserevid") == 777
    assert "<gallery>new.png</gallery>" in page.text


def test_synced_gallery_drops_only_the_default_preamble_task(monkeypatch):
    body = "<gallery>a.png</gallery>"
    src = "{{Init}}\n{{To do}}\n" + body + "\n[[en:A/Image Gallery]]"
    page = _FakeZhPage(src)
    assert len(_run_treat(monkeypatch, page, body)) == 1
    assert page.text == src.replace("{{To do}}\n", "")
    assert not _run_treat(monkeypatch, _FakeZhPage(page.text), body)
    for other in (
        _FakeZhPage(src, title="角色:A"),
        _FakeZhPage(src.replace("To do", "To do|核对图注")),
        _FakeZhPage(src.replace("{{Init}}", "正文")),
        _FakeZhPage(src.replace(body, "")),
    ):
        assert not _run_treat(monkeypatch, other, body if body in other.text else "")


def test_gallery_bot_simulate_never_saves(monkeypatch):
    page = _FakeZhPage("<gallery>old.png</gallery>\n[[en:Rem/Image Gallery]]")
    saves = _run_treat(monkeypatch, page, "<gallery>new.png</gallery>", simulate=True)
    assert saves == []
    assert "old.png" in page.text


def test_gallery_bot_missing_en_page_does_not_save(monkeypatch):
    page = _FakeZhPage("<gallery>old.png</gallery>\n[[en:Rem/Image Gallery]]")
    saves = _run_treat(monkeypatch, page, "", en_missing=True)
    assert saves == []
    assert "old.png" in page.text


def test_gallery_bot_edit_conflict_does_not_raise(monkeypatch):
    import pywikibot.exceptions

    page = _FakeZhPage("<gallery>old.png</gallery>\n[[en:Rem/Image Gallery]]")

    def conflict_save(**kwargs):
        raise pywikibot.exceptions.EditConflictError(0)

    monkeypatch.setattr(page, "save", conflict_save)
    _run_treat(monkeypatch, page, "<gallery>new.png</gallery>")


# endregion


# region 受管图注规范化与成员过滤
def _run_with_real_translation(monkeypatch, page, en_text):
    """跑真实 merge + 图注译名归一，并用独立 fix:translation 回放模拟下游任务。"""
    replay = _build_replay(Counter())
    monkeypatch.setattr(g.pwb.config, "simulate", False)
    monkeypatch.setattr(
        g,
        "load_redirect_context",
        lambda site: ({}, {"file", "category"}),
        raising=False,
    )
    monkeypatch.setattr(g.pwb, "Site", lambda *a, **k: SimpleNamespace(code="en"))
    monkeypatch.setattr(
        g,
        "query_pages",
        lambda site, titles, **params: {
            t: {
                "title": t,
                "revisions": [{"revid": 1, "slots": {"main": {"content": en_text}}}],
            }
            for t in titles
        },
    )
    monkeypatch.setattr(
        g,
        "page_text",
        lambda p: p["revisions"][0]["slots"]["main"]["content"],
    )
    monkeypatch.setattr(
        g,
        "CosmeticChangesToolkit",
        lambda p, **kw: SimpleNamespace(change=lambda text: text),
    )
    results = []
    for _ in range(3):
        before_saves = len(page.saves)
        bot = SimpleNamespace(current_page=page)
        g.GalleryBot.treat_page(bot)
        after_gallery = page.text
        fixed = replay(after_gallery)
        replace_writes = int(fixed != after_gallery)
        page.text = fixed
        results.append((len(page.saves) - before_saves, replace_writes, after_gallery))
    return results


@pytest.mark.parametrize(
    "title,ns,redirect,expected_saves",
    [
        ("角色:某甲", 0, False, 1),  # 普通 ns0 不要求 /图库 后缀
        ("例/图库", 0, False, 1),
        ("File:Example.png", 6, False, 0),
        ("Template:Test", 10, False, 0),
        ("Category:图库", 14, False, 0),
        ("例", 0, True, 0),
    ],
)
def test_gallery_bot_filters_non_mainspace_and_redirects(
    monkeypatch, title, ns, redirect, expected_saves
):
    page = _FakeZhPage(
        "<gallery>\nOld.png\n</gallery>\n[[en:X]]",
        title=title,
        ns=ns,
        redirect=redirect,
    )
    saves = _run_treat(monkeypatch, page, "<gallery>\nNew.png\n</gallery>")
    assert len(saves) == expected_saves
    if not expected_saves:
        assert "Old.png" in page.text and "New.png" not in page.text


def test_gallery_caption_translation_converges_with_fix_translation(monkeypatch):
    zh = (
        "页首保持原样\n"
        "<gallery>\nFile:Old.png\n</gallery>\n"
        "<!--as-is-->贝阿托莉丝<!--/as-is-->\n[[en:Example/Gallery]]\n"
    )
    page = _FakeZhPage(zh)
    en = (
        "<gallery>\n"
        "File:Old.png\n"
        "贝阿托莉丝.png|贝阿托莉丝 贝阿托莉丝\n"
        "File:Sample.png|<!--as-is-->贝阿托莉丝<!--/as-is--> 贝阿托莉丝\n"
        "</gallery>"
    )
    results = _run_with_real_translation(monkeypatch, page, en)
    # 首轮只写图库一次、fix:translation 再改 0 次；后两轮两者均零写
    assert results[0][:2] == (1, 0)
    assert results[1][:2] == (0, 0)
    assert results[2][:2] == (0, 0)
    text = results[-1][2]
    assert "贝阿托莉丝.png|碧翠丝 碧翠丝" in text  # 文件名不改、图注归一
    assert "File:Sample.png|<!--as-is-->贝阿托莉丝<!--/as-is--> 碧翠丝" in text
    assert text.startswith("页首保持原样\n<gallery>")
    assert "<!--as-is-->贝阿托莉丝<!--/as-is-->\n[[en:Example/Gallery]]" in text


def test_gallery_caption_normalization_never_edits_extensionless_filename(
    monkeypatch,
):
    page = _FakeZhPage("<gallery>\nOld.png\n</gallery>\n[[en:Example/Gallery]]")
    saves = _run_treat(
        monkeypatch,
        page,
        "<gallery>\n无扩展名贝阿托莉丝|贝阿托莉丝\n</gallery>",
    )
    assert len(saves) == 1
    assert "无扩展名贝阿托莉丝|碧翠丝" in page.text


def test_gallery_new_image_still_syncs_with_normalized_caption(monkeypatch):
    zh = "{{Init}}\n<gallery>\nFile:Old.png\n</gallery>\n\n[[en:Example/Gallery]]"
    page = _FakeZhPage(zh)
    en = "<gallery>\nFile:Old.png\nFile:New.png|贝阿托莉丝\n</gallery>"
    results = _run_with_real_translation(monkeypatch, page, en)
    assert [r[:2] for r in results] == [(1, 0), (0, 0), (0, 0)]
    assert "File:New.png|碧翠丝" in results[-1][2]
    assert "File:New.png|贝阿托莉丝" not in results[-1][2]


def test_gallery_already_normalized_caption_zero_writes(monkeypatch):
    zh = "{{Init}}\n<gallery>\nFile:Sample.png|碧翠丝\n</gallery>\n\n[[en:Example/Gallery]]"
    page = _FakeZhPage(zh)
    en = "<gallery>\nFile:Sample.png|贝阿托莉丝\n</gallery>"
    results = _run_with_real_translation(monkeypatch, page, en)
    assert [r[:2] for r in results] == [(0, 0), (0, 0), (0, 0)]
    assert results[-1][2] == zh


# endregion


# region R03 / R10 / R17 全链路离线收敛与 ISBN 容错
def _apply_replace_step(monkeypatch, fix_name, text):
    """走真实 ReplaceRobot.treat/apply_replacements（含 inside 与 callable 规则）。"""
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


def _downstream_steps(monkeypatch, text):
    """按 jobs.py 相对顺序跑 date、cosmetic、anti-ve、translation、misc。"""
    import pywikibot as pwb
    from pywikibot.cosmetic_changes import CANCEL, CosmeticChangesToolkit

    out, date_writes = _apply_replace_step(monkeypatch, "date", text)
    page = pwb.Page(lt._zh_site(), "角色:测试")
    cos_out = CosmeticChangesToolkit(page, ignore=CANCEL.METHOD).change(out)
    assert not isinstance(cos_out, bool)
    cos_writes = int(cos_out != out)
    out = cos_out
    steps = [("date", date_writes), ("cosmetic", cos_writes)]
    for name in ("anti-ve", "translation", "misc"):
        out, n = _apply_replace_step(monkeypatch, name, out)
        steps.append((name, n))
    return out, steps


def _run_real_gallery(monkeypatch, page, en_text):
    """不替换 CosmeticChangesToolkit，跑真实图库合并、图注规范化与容错 cosmetic。"""
    from pywikibot.site import BaseSite

    monkeypatch.setattr(g.pwb.config, "simulate", False)
    monkeypatch.setattr(
        g,
        "load_redirect_context",
        lambda site: ({}, {"file", "category"}),
        raising=False,
    )
    en_site = BaseSite("en", "re0")
    monkeypatch.setattr(g.pwb, "Site", lambda *a, **k: en_site)
    monkeypatch.setattr(
        g,
        "query_pages",
        lambda site, titles, **params: {
            t: {
                "title": t,
                "revisions": [{"revid": 1, "slots": {"main": {"content": en_text}}}],
            }
            for t in titles
        },
    )
    monkeypatch.setattr(
        g,
        "page_text",
        lambda p: p["revisions"][0]["slots"]["main"]["content"],
    )
    before = len(page.saves)
    g.GalleryBot.treat_page(SimpleNamespace(current_page=page))
    return len(page.saves) - before


@pytest.mark.parametrize(
    "gallery_body,expect_in_text",
    [
        ("普通.png|贝阿托莉丝", "普通.png|碧翠丝"),
        ("File:无扩展名贝阿托莉丝|贝阿托莉丝", "File:无扩展名贝阿托莉丝|碧翠丝"),
        ("无扩展名贝阿托莉丝|贝阿托莉丝", "无扩展名贝阿托莉丝|碧翠丝"),
        ("アル・テスト.png|说明 ・", "アル・テスト.png|说明 ·"),
        ("test.png|上<br>下", "test.png|上<br>下"),
        ("test.png|“说明”", "test.png|「说明」"),
        ("无扩展名贝阿托莉丝", "无扩展名贝阿托莉丝"),
    ],
)
def test_gallery_three_round_convergence_with_real_fixes_and_cosmetic(
    monkeypatch, gallery_body, expect_in_text
):
    zh = (
        "{{Infobox book| cover = Monthly Comic Alive July 2026 Cover.png\n"
        "| image = 贝阿托莉丝.png}}\n"
        f"<gallery>\n{gallery_body}\n</gallery>\n"
        "[[File:アル・テスト.png|thumb|贝阿托莉丝]]\n"
        "正文贝阿托莉丝与 July 2026、其她引号“说明”。<br>\n"
        "[[en:Example/Gallery]]\n"
    )
    page = _FakeZhPage(zh)
    en = f"<gallery>\n{gallery_body}\n</gallery>\n"

    r1_gal = _run_real_gallery(monkeypatch, page, en)
    r1_after, r1_steps = _downstream_steps(monkeypatch, page.text)
    page.text = r1_after

    # 第一轮：图库保存一次；后续步骤只改图库外正文正例，不改文件名或图库结构
    assert r1_gal == 1
    assert expect_in_text in r1_after
    assert "アル・テスト.png" in r1_after
    assert "| cover = Monthly Comic Alive July 2026 Cover.png" in r1_after
    assert "| image = 贝阿托莉丝.png" in r1_after
    assert "[[File:アル・テスト.png|thumb|碧翠丝]]" in r1_after
    assert dict(r1_steps)["translation"] == 1
    assert dict(r1_steps)["date"] == 1
    assert dict(r1_steps)["anti-ve"] == 1
    assert "正文碧翠丝与 2026-07" in r1_after

    for _ in range(2):
        gal_writes = _run_real_gallery(monkeypatch, page, en)
        final_text, steps = _downstream_steps(monkeypatch, page.text)
        assert gal_writes == 0
        assert all(n == 0 for _, n in steps), steps
        assert final_text == page.text


def test_gallery_inline_single_line_and_multiline_as_is_converge(monkeypatch):
    gal = (
        "<gallery>贝阿托莉丝.png|贝阿托莉丝</gallery>\n"
        "<gallery>\n"
        "a.png|<!--as-is-->贝阿托莉丝\n"
        "b.png|贝阿托莉丝\n"
        "c.png|贝阿托莉丝<!--/as-is--> 贝阿托莉丝\n"
        "</gallery>\n"
    )
    zh = gal + "[[en:Example/Gallery]]\n"
    page = _FakeZhPage(zh)
    r1_gal = _run_real_gallery(monkeypatch, page, gal)
    r1_after, r1_steps = _downstream_steps(monkeypatch, page.text)
    page.text = r1_after
    assert r1_gal == 1
    assert all(n == 0 for _, n in r1_steps), r1_steps
    assert "<gallery>贝阿托莉丝.png|碧翠丝</gallery>" in r1_after
    assert (
        "a.png|<!--as-is-->贝阿托莉丝\nb.png|贝阿托莉丝\nc.png|贝阿托莉丝<!--/as-is--> 碧翠丝"
        in r1_after
    )

    for _ in range(2):
        assert _run_real_gallery(monkeypatch, page, gal) == 0
        final_text, steps = _downstream_steps(monkeypatch, page.text)
        assert all(n == 0 for _, n in steps), steps
        assert final_text == page.text


def test_gallery_sync_new_image_and_edited_caption_and_unlink_exit(monkeypatch):
    zh = "<gallery>\nOld.png|旧图注\n</gallery>\n[[en:Example/Gallery]]\n"
    en1 = "<gallery>\nOld.png|贝阿托莉丝\n</gallery>"
    page = _FakeZhPage(zh)
    assert _run_real_gallery(monkeypatch, page, en1) == 1
    assert "Old.png|碧翠丝" in page.text

    en2 = "<gallery>\nOld.png|改后贝阿托莉丝\nNewFile.png|库鲁刚\n</gallery>"
    assert _run_real_gallery(monkeypatch, page, en2) == 1
    assert "NewFile.png|库尔干" in page.text and "Old.png|改后碧翠丝" in page.text
    assert _run_real_gallery(monkeypatch, page, en2) == 0

    page.text = page.text.replace("[[en:Example/Gallery]]", "")
    en3 = "<gallery>\nCompletelyNew.png|贝阿托莉丝\n</gallery>"
    assert _run_real_gallery(monkeypatch, page, en3) == 0
    assert "CompletelyNew.png" not in page.text


def _run_formal_replace_editpage(monkeypatch, job_name, page_texts):
    """以正式任务参数跑 replace CLI + Page.save，仅在最末端 site.editpage 截获载荷。"""
    from unittest.mock import Mock

    from test_fork_redirect import Wiki, install_site

    import pywikibot as pwb
    from pywikibot import config
    from pywikibot.site import Namespace
    from src.jobs.jobs import jobs
    from src.jobs.run_job import build_cmd
    from src.tools.audit_translation_log import _load_replace_module

    class Site(Wiki):
        @staticmethod
        def _build_namespaces():
            return Namespace.builtin_namespaces() | {
                828: Namespace(828, "Module", case="first-letter")
            }

        def interwiki(self, prefix):
            raise KeyError(prefix)

        def editpage(self, page, **kwargs):
            title = page.title()
            self.saves.append((title, page.text))
            rev = self.pages[title][0] + 1 if title in self.pages else 1
            self.pages[title] = (rev, page.text)
            return True

    site = Site()
    install_site(site, monkeypatch)
    monkeypatch.setattr(site, "login", Mock(), raising=False)
    monkeypatch.setattr(site, "allpages", lambda **kw: iter(()), raising=False)
    monkeypatch.setattr(site, "mediawiki_message", lambda key: ", ", raising=False)
    monkeypatch.setattr(pwb.Page, "has_permission", lambda page: True, raising=False)
    monkeypatch.setattr(config, "cosmetic_changes", False)
    site.pages = {t: (1, txt) for t, txt in page_texts.items()}
    site.saves.clear()

    mod = _load_replace_module()
    monkeypatch.setattr(
        mod,
        "_build_generator",
        lambda *a, **k: (pwb.Page(site, t) for t in page_texts),
    )
    job = next(j for j in jobs if j.name == job_name)
    cmd = build_cmd(job.cmd)
    assert cmd[2] == "replace" and "-always" in cmd
    mod.main(*cmd[3:])
    return site.saves


@pytest.mark.parametrize(
    "fix_name", ["fix:translation", "fix:misc", "fix:anti-ve", "fix:date"]
)
def test_formal_replace_editpage_payloads_leave_media_untouched(monkeypatch, fix_name):
    zh = "<gallery>old.png</gallery>\n[[en:Example/Gallery]]\n"
    en = (
        "<gallery>\n"
        "File:无扩展名贝阿托莉丝|贝阿托莉丝\n"
        "アル・テスト.png|上<br>下 “说明”\n"
        "</gallery>\n"
        "[[File:アル・テスト.png|thumb|贝阿托莉丝]]\n"
    )
    page = _FakeZhPage(zh)
    assert _run_real_gallery(monkeypatch, page, en) == 1
    baseline = page.text
    saves = _run_formal_replace_editpage(
        monkeypatch, fix_name, {"角色:甲/图库": baseline}
    )
    assert saves == [], (fix_name, saves)

    # 正面对照：同一正式入口对散文真实写入 editpage，证明拦截有效
    positive = {
        "fix:translation": (
            "正文贝阿托莉丝与精靈。",
            "正文碧翠丝与{{Seirei or Elf}}。",
        ),
        "fix:misc": ("散文・与“引号”。", "散文·与「引号」。"),
        "fix:anti-ve": ("甲<br>乙", "甲\n\n乙"),
        "fix:date": ("发售 July 2026", "发售 2026-07"),
    }[fix_name]
    pos_saves = _run_formal_replace_editpage(
        monkeypatch, fix_name, {"普通条目": positive[0]}
    )
    assert [t for t, _ in pos_saves] == ["普通条目"]
    assert pos_saves[0][1] == positive[1]

    # 同一页面兼有图库与正文触发词时，截获的 editpage 载荷只改图库外正文
    mixed = baseline + "\n图外贝阿托莉丝 ・ “引号” July 2026 换<br>行\n"
    gal_block = baseline.split("<gallery>", 1)[1].split("</gallery>", 1)[0]
    mixed_saves = _run_formal_replace_editpage(monkeypatch, fix_name, {"混合页": mixed})
    assert len(mixed_saves) == 1
    payload = mixed_saves[0][1]
    assert payload.split("<gallery>", 1)[1].split("</gallery>", 1)[0] == gal_block
    outside = payload.split("</gallery>", 1)[1]
    expected_outside = {
        "fix:translation": "图外碧翠丝",
        "fix:misc": "·",
        "fix:anti-ve": "换\n\n行",
        "fix:date": "2026-07",
    }[fix_name]
    assert expected_outside in outside


def test_gallery_invalid_isbn_does_not_block_save_or_next_page(monkeypatch):
    import pywikibot.exceptions as exc

    page1 = _FakeZhPage(
        "<gallery>old1.png</gallery>\nISBN 123-4\n[[en:A/Gallery]]\n",
        title="甲/图库",
    )
    page2 = _FakeZhPage(
        "<gallery>old2.png</gallery>\n[[en:B/Gallery]]\n", title="乙/图库"
    )
    en_by_title = {
        "A/Gallery": "<gallery>\nnew1.png\n</gallery>",
        "B/Gallery": "<gallery>\nnew2.png\n</gallery>",
    }
    monkeypatch.setattr(g.pwb.config, "simulate", False)
    from pywikibot.site import BaseSite

    monkeypatch.setattr(
        g,
        "load_redirect_context",
        lambda site: ({}, {"file", "category"}),
        raising=False,
    )
    monkeypatch.setattr(g.pwb, "Site", lambda *a, **k: BaseSite("en", "re0"))
    monkeypatch.setattr(
        g,
        "query_pages",
        lambda site, titles, **params: {
            t: {
                "title": t,
                "revisions": [
                    {"revid": 1, "slots": {"main": {"content": en_by_title[t]}}}
                ],
            }
            for t in titles
        },
    )
    monkeypatch.setattr(
        g, "page_text", lambda p: p["revisions"][0]["slots"]["main"]["content"]
    )

    g.GalleryBot.treat_page(SimpleNamespace(current_page=page1))
    assert (
        len(page1.saves) == 1
        and "new1.png" in page1.text
        and "ISBN 123-4" in page1.text
    )

    g.GalleryBot.treat_page(SimpleNamespace(current_page=page1))
    assert len(page1.saves) == 1  # 第二轮固定 en 源不再触发图库保存

    g.GalleryBot.treat_page(SimpleNamespace(current_page=page2))
    assert len(page2.saves) == 1 and "new2.png" in page2.text

    # 取数系统错误仍上抛
    def fail_query(*a, **k):
        raise exc.ServerError("outage")

    monkeypatch.setattr(g, "query_pages", fail_query)
    with pytest.raises(exc.ServerError, match="outage"):
        g.GalleryBot.treat_page(
            SimpleNamespace(current_page=_FakeZhPage("<gallery>x</gallery>\n[[en:Y]]"))
        )

    # 保存系统错误（非 EditConflictError）仍上抛
    monkeypatch.setattr(
        g,
        "query_pages",
        lambda *a, **k: {
            "Y": {
                "revisions": [
                    {
                        "revid": 1,
                        "slots": {"main": {"content": "<gallery>new</gallery>"}},
                    }
                ]
            }
        },
    )
    bad_save_page = _FakeZhPage("<gallery>old</gallery>\n[[en:Y]]")

    def fail_save(**kwargs):
        raise exc.ServerError("save outage")

    monkeypatch.setattr(bad_save_page, "save", fail_save)
    with pytest.raises(exc.ServerError, match="save outage"):
        g.GalleryBot.treat_page(SimpleNamespace(current_page=bad_save_page))


def test_caption_normalization_respects_protection_across_gallery_boundary():
    text = (
        "贝阿托莉丝<!--as-is-->\n<gallery>\n"
        "Test.png|贝阿托莉丝 <!--/as-is-->贝阿托莉丝\n</gallery>\n"
        "“不改图库外”"
    )
    expected = text.replace("<!--/as-is-->贝阿托莉丝", "<!--/as-is-->碧翠丝")
    assert g.normalize_gallery_captions(text) == expected
    assert g.normalize_gallery_captions(expected) == expected


def test_caption_normalization_resolves_links_only_inside_gallery(monkeypatch):
    from test_fixing_redirects import SITE, SKIP

    text = (
        "正文[[Old]]\n<gallery>\n"
        "Old.png|[[Old]]\n"
        "[[File:Old.png|thumb|[[Old]]]]\n"
        "<nowiki>[[Old]]</nowiki>\n"
        "</gallery>\n"
    )
    out = g.normalize_gallery_captions(
        text, site=SITE, redirect_context=({"Old": ("New", None)}, SKIP)
    )
    assert out.startswith("正文[[Old]]\n<gallery>\n")
    assert "Old.png|[[New|Old]]" in out
    # 嵌套在文件链接标签内的内链与上游 rewrite_links 一致不单独命中，两侧输出相同
    assert "[[File:Old.png|thumb|[[Old]]]]" in out
    assert "<nowiki>[[Old]]</nowiki>" in out
    again = g.normalize_gallery_captions(
        out, site=SITE, redirect_context=({"Old": ("New", None)}, SKIP)
    )
    assert again == out
