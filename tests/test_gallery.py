"""src/scripts/re0_gallery.py 的测试（不触碰 wiki、不触网）。"""

from types import SimpleNamespace

from repo_loader import load_module

g = load_module("re0_gallery", "src/scripts/re0_gallery.py")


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
    assert "incorrect tabber format" in res.message


def test_count_mismatch_tabber_still_mismatch_returns_none():
    """整块同步后数量仍不一致（en 块外还有画廊），报错返回 None。"""
    zh = "{{Tab}}\n<tabber>\n<gallery>old.png</gallery>\n</tabber>\n[[Category:X]]"
    en = (
        "{{Tab}}\n<tabber>\n<gallery>new1.png</gallery>\n<gallery>new2.png</gallery>\n"
        "</tabber>\n[[Category:Y]]\n<gallery>new3.png</gallery>"
    )
    res = g.merge_galleries(zh, en)
    assert res.text is None and res.is_tabber
    assert "still mismatch" in res.message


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
    """解析函数（#if、#tag:tabber）内的画廊受保护，两侧计数与替换都只针对外部画廊。"""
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
    def __init__(self, text, revid=777):
        self._title = "菜月·昴/图库"
        self.text = text
        self.latest_revision = SimpleNamespace(revid=revid)
        self.latest_revision_id = revid
        self.saves = []

    def title(self):
        return self._title

    def save(self, **kwargs):
        self.saves.append(kwargs)


def _run_treat(monkeypatch, page, en_text, simulate=False, en_missing=False):
    monkeypatch.setattr(g.pwb.config, "simulate", simulate)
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
        lambda p: SimpleNamespace(change=lambda text: text),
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
