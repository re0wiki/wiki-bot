"""llm_translate 的 en→zh 机械转换层测试（离线，不触 wiki）。"""

from repo_loader import load_module

lt = load_module("llm_translate", "src/tools/llm_translate.py")


# ------------------------------------------------------------ 模板名 / 内链


def test_convert_template_names():
    src = "{{Character\n|Name = X\n}}\n{{Re:Zero Light Novel Volumes| name = Y}}\n{{Quote|z}}\n"
    out = lt.convert_template_names(src)
    assert "{{Infobox character\n" in out
    assert "{{Infobox book| name = Y}}" in out
    assert "{{Quote|z}}" in out  # 映射表外的模板不动


def test_convert_links():
    mapping = {"Natsuki Subaru": "角色:菜月·昴", "Emilia": "角色:爱蜜莉雅"}
    src = "[[Natsuki Subaru]] said [[Emilia|her]]... [[Unknown Page]] [[File:X.png]]"
    out = lt.convert_links(src, mapping)
    assert "[[角色:菜月·昴|Natsuki Subaru]]" in out  # 裸链补 en 显示文字，留 agent 翻译
    assert "[[角色:爱蜜莉雅|her]]" in out  # 已有显示文字保留
    assert "[[Unknown Page]]" in out  # 未解析原样
    assert "[[File:X.png]]" in out  # 文件链不在映射内，原样


def test_convert_links_anchor():
    # # 锚点经 resolve_links 保留进映射，convert_links 整体替换
    mapping = {"Minor Characters#Aheem Lavril": "角色:次要角色#Aheem Lavril"}
    src = "his son [[Minor Characters#Aheem Lavril|Aheem Lavril]]"
    out = lt.convert_links(src, mapping)
    assert "[[角色:次要角色#Aheem Lavril|Aheem Lavril]]" in out


def test_convert_links_case_fallback():
    # cosmetic 的 cleanUpLinks 会把 [[Meteor|meteor]] 折叠成 [[meteor]]
    # （MediaWiki 首字母大小写等价、管道冗余），映射键仍是 en 原标题大小写
    mapping = {"Meteor": "术语:魔法器"}
    assert lt.convert_links("a [[meteor]] b", mapping) == "a [[术语:魔法器|meteor]] b"
    assert lt.convert_links("[[meteor|流星]]", mapping) == "[[术语:魔法器|流星]]"
    # 回退也救不了的未解析名原样保留
    assert lt.convert_links("[[mystery]]", mapping) == "[[mystery]]"


def test_convert_links_underscore_space_identity_keeps_namespace_and_anchor():
    mapping = {
        "Test_Page": "角色:目标",
        "Minor Characters#Aheem Lavril": "角色:次要角色#Aheem",
    }
    assert lt.convert_links("[[Test Page|Caption]]", mapping) == "[[角色:目标|Caption]]"
    assert (
        lt.convert_links("[[test page|Caption]]", mapping)
        == "[[test page|Caption]]"  # 非首字母 Page 大小写不同，不算同一标题
    )
    assert (
        lt.convert_links("[[minor Characters#Aheem Lavril|A]]", mapping)
        == "[[角色:次要角色#Aheem|A]]"
    )
    assert (
        lt.convert_links("[[minor characters#Aheem Lavril|A]]", mapping)
        == "[[minor characters#Aheem Lavril|A]]"  # 非首字母 C 大小写不同
    )
    assert (
        lt.convert_links("[[Minor Characters#Other Anchor|A]]", mapping)
        == "[[Minor Characters#Other Anchor|A]]"
    )


def test_resolve_links_normalized_redirect_chain_and_cycle(monkeypatch):
    response = {
        "query": {
            "pages": [{"title": "C"}, {"title": "Plain"}],
            "normalized": [{"from": "demi-human", "to": "Demi-human"}],
            "redirects": [
                {"from": "Demi-human", "to": "Demi-Human"},
                {"from": "Demi-Human", "to": "C"},
                {"from": "Loop", "to": "Loop"},
            ],
        }
    }
    monkeypatch.setattr(lt, "api", lambda *args, **kwargs: response)
    mapping, unresolved = lt.resolve_links(
        "[[demi-human#Abilities]] [[Plain]] [[Loop]]"
    )
    assert mapping == {"demi-human#Abilities": "C#Abilities", "Plain": "Plain"}
    assert unresolved == ["Loop"]


def test_resolve_links_redirect_cycles_are_unresolved_even_when_pages_returned(
    monkeypatch,
):
    response = {
        "query": {
            "pages": [{"title": "A"}, {"title": "B"}, {"title": "Loop"}],
            "redirects": [
                {"from": "A", "to": "B"},
                {"from": "B", "to": "A"},
                {"from": "Loop", "to": "Loop"},
            ],
        }
    }
    monkeypatch.setattr(lt, "api", lambda *args, **kwargs: response)
    mapping, unresolved = lt.resolve_links("[[A]] [[Loop]]")
    assert mapping == {}
    assert unresolved == ["A", "Loop"]


# ------------------------------------------------------------ 信息框参数解析

ZH_INLINE_BLOCK = """{{Infobox game | name = Re:从零开始的异世界生活 DEATH OR KISS

| image = Death or Kiss.jpg
| genre = Adventure
| modes = }}"""

CONV_GAME_BLOCK = """{{Infobox game
| name = Re:Zero -DEATH OR KISS-
| image = Death or Kiss.jpg
| genre = Adventure
| modes = }}"""


def test_parse_params_inline_head_and_tail():
    """粘在模板头/尾行的内联参数也解析出来（zh 常见写法）。"""
    head, params, tail = lt.parse_params(ZH_INLINE_BLOCK)
    assert head == "{{Infobox game"
    assert tail == "}}"
    assert [n for n, _ in params] == ["name", "image", "genre", "modes"]
    assert lt.param_value(params[0][1]) == "Re:从零开始的异世界生活 DEATH OR KISS"
    assert lt.param_value(params[-1][1]) == ""


def test_parse_params_pipe_inside_link_not_split():
    """链接显示文字里的 | 不是参数边界。"""
    line = "{{Infobox game | name = [[术语:魔法器|魔法器]] 是核心 | image = a.jpg"
    head, params = lt.split_head(line)
    assert head == "{{Infobox game"
    assert params == ["| name = [[术语:魔法器|魔法器]] 是核心", "| image = a.jpg"]


def test_merge_infobox_zh_inline_head_curation():
    """zh 策展字段粘在头行也能被合并保留（不再漏回 en 值）。"""
    out = lt.merge_infobox(CONV_GAME_BLOCK, ZH_INLINE_BLOCK)
    assert "| name = Re:从零开始的异世界生活 DEATH OR KISS" in out
    assert "Re:Zero -DEATH OR KISS-" not in out


def test_merge_infobox_zh_inline_tail_curation():
    """zh 策展值粘在尾行（| modes = 单人 }}）同样参与合并。"""
    zh = ZH_INLINE_BLOCK.replace("| modes = }}", "| modes = 单人 }}")
    out = lt.merge_infobox(CONV_GAME_BLOCK, zh)
    assert "| modes = 单人" in out


# ------------------------------------------------------------ 信息框合并


def test_merge_infobox_cjk_curation_wins():
    conv = "{{Infobox character\n| name = Natsuki Subaru\n| birthday = April 1\n}}\n"
    zh = (
        "{{Infobox character\n| name = 菜月·昴\n"
        "| birthday = 4月1日<ref>考据</ref>\n| voice_zh_cn = \n}}\n"
    )
    out = lt.merge_infobox(conv, zh)
    assert "| name = 菜月·昴" in out  # zh 策展值保留
    assert "4月1日<ref>考据</ref>" in out
    assert "April 1" not in out
    assert "| voice_zh_cn = " in out  # zh 独有参数保留（空值也留，模板渲染需要）


def test_merge_infobox_residue_uses_en():
    conv = "{{Infobox book\n| date_ja = 2014-01-24\n| isbn_ja = 978-4-04-066208-4\n}}\n"
    zh = "{{Infobox book\n| date_ja = January 24, 2014\n| isbn_ko = 979-x\n}}\n"
    out = lt.merge_infobox(conv, zh)
    assert "| date_ja = 2014-01-24" in out  # 英文残留跟 en 转换值
    assert "January" not in out
    assert "| isbn_ja = 978-4-04-066208-4" in out
    assert "| isbn_ko = 979-x" in out  # zh 独有行块尾保留


def test_merge_infobox_image_guard():
    conv = "{{Infobox character\n| image = <gallery>\nEp1.png|Anime\n</gallery>\n}}\n"
    zh = "{{Infobox character\n| image_a = <gallery>\n菜月·昴 动画.png|TV\n</gallery>\n| image = \n}}\n"
    out = lt.merge_infobox(conv, zh)
    assert "Ep1.png" not in out  # zh 有分媒介图库时 en 的单 image 丢弃
    assert "菜月·昴 动画.png|TV" in out  # 多行 gallery 值完整保留


def test_merge_infobox_drop_rules():
    conv = "{{Infobox character\n| name = X\n}}\n"
    zh = (
        "{{Infobox character\n| name = 菜月·昴\n| previous = [[动画:第1集]]\n"
        "| name_ja_romaji = 手写值\n}}\n"
    )
    out = lt.merge_infobox(conv, zh)
    assert "previous" not in out  # fix:para 删除对象不复活
    assert "name_ja_romaji" not in out  # character 的废弃字段不复活


def test_merge_structure_zh_only_infobox_kept():
    conv = "正文段。\n"
    zh = "{{Infobox event\n| name = 原创事件\n}}\n\n正文。\n"
    out = lt.merge_structure(conv, zh)
    assert out.startswith("{{Infobox event\n| name = 原创事件\n}}\n正文段。")


def test_merge_structure_no_infobox():
    assert lt.merge_structure("纯 prose。\n", "zh prose。\n") == "纯 prose。\n"


def test_split_en_body_strips_navigation():
    # 页尾 ==Navigation== + navbox 群剥离（navbox 全在 template-remove 清单）
    body = lt.split_en_body(
        "{{Parent Tab |tab1 = Information}}\n"
        "正文。\n\n"
        "==Navigation==\n"
        "{{Royal Selection Navbox}}\n"
        "{{Lugunica Navbox}}\n"
        "[[Category:Terminology]]\n"
        "[[de:X]]\n"
    )
    assert body == "正文。\n"


def test_en_categories_outside_tail_are_not_content():
    src = "[[Category:First|Z]]\n正文[[:Category:Link]]\n[[category:Second]]\n{{References}}\n"
    assert lt.split_en_body(src) == "正文[[:Category:Link]]\n"


def test_split_en_body_trailing_navbox_without_heading():
    body = lt.split_en_body("正文。\n\n{{LN Navigation}}\n")
    assert body == "正文。\n"


def test_split_en_body_preserves_content_templates():
    src = (
        "{{Quote|A quote}}\n"
        "{{Infobox character| name = Subaru}}\n"
        "正文。\n"
        "{{Quote|Another quote}}\n"
    )
    assert lt.split_en_body(src) == src


def test_split_en_body_strips_maintenance_templates():
    body = lt.split_en_body(
        "{{Construction}}\n{{Parent Tab|tab1 = Information}}\n正文。\n{{References}}\n"
    )
    assert body == "正文。\n"


# ------------------------------------------------------------ 端到端（真实 fix 表规则）


def test_convert_en_body_end_to_end():
    body = (
        "{{Re:Zero Light Novel Volumes\n"
        "|Name = Re:Zero Light Novel Volume 1\n"
        "|Pages = 292 (Japanese)<br>312 (Korean)\n"
        "|Release Date = January 24, 2014 (Japanese)<br>July 19, 2016 (English)\n"
        "|Cover = [[Emilia]]<br>[[Puck]]\n"
        "| previous = none\n"
        "}}\n"
        "==Synopsis==\n"
        "[[Natsuki Subaru]] is summoned.\n"
    )
    zh_text = "{{Init}}\n{{Infobox book\n| painter = [[wikipedia:zh:大塚真一郎|大塚真一郎]]\n}}\n\n旧文。\n\n[[en:Re:Zero Light Novel Volume 1]]\n"
    mapping = {
        "Emilia": "角色:爱蜜莉雅",
        "Puck": "角色:帕克",
        "Natsuki Subaru": "角色:菜月·昴",
    }
    out = lt.convert_en_body(body, zh_text, mapping, "小说:1卷")
    assert "{{Infobox book" in out  # 模板名归一
    assert "| name = Re:Zero Light Novel Volume 1" in out  # 参数名归一
    assert "| pages_ja = 292\n| pages_ko = 312" in out  # 堆积拆分
    assert "| date_ja = 2014-01-24" in out and "| date_en = 2016-07-19" in out  # 日期
    assert "previous" not in out  # 删行规则
    assert "[[角色:爱蜜莉雅|Emilia]]" in out  # 内链目标替换
    assert "== 梗概 ==" in out  # 标题归一
    assert "[[角色:菜月·昴|Natsuki Subaru]] is summoned." in out
    assert "大塚真一郎" in out  # zh 独有字段合并保留


def test_convert_en_body_history_heading_by_prefix():
    """History 章节名按 zh 页面前缀分派：角色→经历，术语→历史，其他不动。"""
    body = "==History==\nfoo\n"
    out = lt.convert_en_body(body, "", {}, "角色:X")
    assert "== 经历 ==" in out and "History" not in out
    out = lt.convert_en_body(body, "", {}, "术语:X")
    assert "== 历史 ==" in out and "History" not in out
    out = lt.convert_en_body(body, "", {}, "小说:X")
    assert "== History ==" in out  # 其他前缀不归一


# ------------------------------------------------------------ 同行框架/内容模板与单行信息框


def test_split_en_body_keeps_quote_glued_to_frame_template():
    """同行 {{Parent Tab}}{{Quote|...}} 只能剥框架调用，不能丢掉相邻内容模板。"""
    quote = "{{Quote|Text that absolutely must not be lost.}}"
    for src in (
        f"{{{{Parent Tab}}}}{quote}",
        f"{{{{Parent Tab|tab1 = Info}}}}{quote}",
        f"{{{{Construction}}}}\n{{{{Parent Tab}}}}{quote}\n正文补充内容，长度足够二十字符。",
    ):
        body = lt.split_en_body(src)
        assert quote in body and "Parent Tab" not in body and "Construction" not in body


def test_split_en_body_keeps_trailing_content_glued_to_navbox():
    quote = "{{Quote|Trailing quote that must survive frame removal.}}"
    body = lt.split_en_body(f"正文段落。\n{{{{LN Navigation}}}}{quote}\n[[de:X]]\n")
    assert quote in body and "Navigation" not in body


def test_parse_params_single_line_block():
    head, params, tail = lt.parse_params("{{Infobox book| name = Y| pages = 100}}")
    assert head == "{{Infobox book" and tail == "}}"
    assert [n for n, _ in params] == ["name", "pages"]
    assert lt.param_value(params[0][1]) == "Y"


def _assert_single_infobox(out, expected_values, forbidden=()):
    blocks = lt.find_infoboxes(out)
    assert len(blocks) == 1, out
    for text in expected_values:
        assert text in out, out
    for text in forbidden:
        assert text not in out, out
    # 块外不得有游离的参数行
    s, e, _ = blocks[0]
    outside = out[:s] + out[e:]
    assert not any(line.strip().startswith("|") for line in outside.splitlines()), out


def test_merge_infobox_single_single_combination():
    out = lt.merge_structure(
        "{{Infobox book| name = Y| pages = 120}}\n正文。",
        "{{Infobox book| name = 中文书名| isbn_ko = 979-x}}\n旧文。",
    )
    _assert_single_infobox(
        out, ["| name = 中文书名", "| pages = 120", "| isbn_ko = 979-x"], ["Y\n"]
    )


def test_merge_infobox_single_conv_multi_zh_combination():
    out = lt.merge_structure(
        "{{Infobox book| name = Y| pages = 120}}",
        "{{Infobox book\n| name = 中文书名\n| isbn_ko = 979-x\n}}\n",
    )
    _assert_single_infobox(
        out, ["| name = 中文书名", "| pages = 120", "| isbn_ko = 979-x"]
    )


def test_merge_infobox_multi_conv_single_zh_combination():
    out = lt.merge_structure(
        "{{Infobox book\n| name = Y\n| pages = 120\n}}",
        "{{Infobox book| name = 中文书名| isbn_ko = 979-x}}",
    )
    _assert_single_infobox(
        out, ["| name = 中文书名", "| pages = 120", "| isbn_ko = 979-x"]
    )


def test_merge_infobox_nested_template_and_link_values_not_split():
    conv = (
        "{{Infobox character| image = {{Gallery box\n| item = a|b\n}}\n"
        "| link = [[File:x.png|thumb|200px]]\n| 1 = first\n}}"
    )
    zh = (
        "{{Infobox character| image = {{Gallery box\n| item = 中文图\n}}\n"
        "| link = old value\n| 1 = 中文序}}\n"
    )
    out = lt.merge_infobox(conv, zh)
    _assert_single_infobox(
        out,
        [
            "| image = {{Gallery box\n| item = 中文图\n}}",
            "| 1 = 中文序",
            "[[File:x.png",
        ],
    )
    # 内层 item 不能变成信息框顶层参数
    assert not any(name == "item" for name, _ in lt.parse_params(out)[1])


# ------------------------------------------------------------ 离线 site 与 replace.py 例外


def test_zh_site_is_offline_base_site_and_cosmetic_keeps_toolkit_rules(monkeypatch):
    """cosmetic 用无网 BaseSite 跑真实 CosmeticChangesToolkit，不吞方法异常也不触网。"""
    import pywikibot

    logged = []
    monkeypatch.setattr(pywikibot, "warning", lambda *a, **k: logged.append(a))
    monkeypatch.setattr(pywikibot, "error", lambda *a, **k: logged.append(a))

    site = lt._zh_site()
    assert isinstance(site, pywikibot.site.BaseSite)
    assert not isinstance(site, pywikibot.site.APISite)
    assert site.family is not pywikibot.family.Family.load("re0")
    assert not site.isInterwikiLink("角色:爱蜜莉雅")
    assert site.isInterwikiLink("en:Emilia")

    body = (
        "==Synopsis==\n"
        "[[Meteor|meteor]] and [[en:Other Page]] and [[File:Example.jpg|thumb|x]].\n"
        "*item one\n"
        "[[Category:Foo]]\n"
    )
    out = lt.convert_en_body(body, "", {"Meteor": "术语:魔法器"}, "术语:测试")
    assert "== 梗概 ==" in out
    assert "[[术语:魔法器|meteor]]" in out
    assert "[[en:Other Page]]" in out
    assert "* item one" in out
    assert logged == []


def test_apply_fix_honors_inside_and_tag_exceptions_without_mutating_fix():
    fix = {
        "regex": True,
        "nocase": True,
        "exceptions": {
            "inside-tags": ["keep"],
            "inside": [r"<protect>.*?</protect>"],
        },
        "replacements": [("foo", "BAR")],
    }
    src = "foo FOO <!--as-is-->foo<!--/as-is--> <protect>foo</protect>\n"
    out = lt.apply_fix(src, fix)
    assert out.startswith("BAR BAR <!--as-is-->foo<!--/as-is-->")
    assert "<protect>foo</protect>" in out
    assert fix["exceptions"]["inside"] == [r"<protect>.*?</protect>"]


def test_apply_fix_non_regex_inside_exception_is_escaped():
    fix = {
        "regex": False,
        "nocase": False,
        "exceptions": {"inside": ["c.d"]},
        "replacements": [("c", "K")],
    }
    # 非正则 inside 模式按字面转义保护：c.d 被保护，cxd 不保护
    assert lt.apply_fix("c.d cxd", fix) == "c.d Kxd"
