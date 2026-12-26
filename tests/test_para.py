"""para fix 的 previous/next 参数删除规则测试（离线，不触 wiki）。"""

import importlib
from typing import Any

import pytest
import regex as re

from pywikibot import textlib

fx = importlib.import_module("pywikibot.fixes")

# user_fixes 定义在 user-fixes.py，由 pwb/pywikibot/fixes.py 末尾 exec 进自己的
# globals，静态检查不可见，故经 __dict__ 取（同 test_translation.py 模式）。
user_fixes: dict[str, Any] = fx.__dict__["user_fixes"]


def apply_para(text: str) -> str:
    """模拟 replace.py 引擎：顺序应用全部 replacements（regex + nocase）。"""
    for pat, repl in user_fixes["para"]["replacements"]:
        text = re.sub(pat, repl, text, flags=re.IGNORECASE)
    return text


def test_plain_line_removed():
    src = "{{Infobox anime\n| name = X\n| previous = [[动画:第79集|Episode 79]]\n| next = [[动画:第81集|Episode 81]]}}\n"
    out = apply_para(src)
    assert out == "{{Infobox anime\n| name = X\n}}\n"


def test_closing_braces_preserved():
    src = "{{Infobox anime\n| name = X\n| next = [[动画:第81集|Episode 81]]}}\n"
    assert apply_para(src) == "{{Infobox anime\n| name = X\n}}\n"


def test_empty_value_attached_braces():
    # 形态：空值且与模板闭合同行（| next =}}）
    src = "{{Infobox bd\n| name = X\n| next =}}\n"
    assert apply_para(src) == "{{Infobox bd\n| name = X\n}}\n"


def test_empty_value_then_next_param_not_swallowed():
    # 空值独占一行时不得吞掉下一行参数
    src = "{{Infobox book\n| next = \n| cover = X\n}}\n"
    assert apply_para(src) == "{{Infobox book\n| cover = X\n}}\n"


def test_no_space_variant():
    src = "{{Infobox anime\n| name=X\n|previous=[[动画:第79集]]\n}}\n"
    # 既有的 Name→name 归一规则顺带把 | name=X 改成 | name =X，属预期行为
    assert apply_para(src) == "{{Infobox anime\n| name =X\n}}\n"


def test_similar_param_names_untouched():
    # Infobox character 的合法字段，不得误伤
    src = "{{Infobox character\n| previous_affiliation = [[术语:王国]]\n| next_episode = x\n}}\n"
    assert apply_para(src) == src


def test_para_removes_romaji_without_literal_backreference():
    src = (
        "{{Infobox character\n"
        "| name = Pooka\n"
        "| name_ja = プーカ\n"
        "| name_ja_romaji = Pūka\n"
        "| alias =\n"
        "}}\n"
    )
    assert apply_para(src) == (
        "{{Infobox character\n| name = Pooka\n| name_ja = プーカ\n| alias =\n}}\n"
    )


def test_tabber_separator_untouched():
    # tabber 分隔行 `|-| X =` 形似参数行但非信息框参数，不得归一
    # （误伤实证：|-| Light Novel = 曾被打成 |-| novel = 并残留至今）
    src = "<tabber>\n|-| Light Novel =\nfoo.png\n|-| Manga =\nbar.png\n</tabber>\n"
    assert apply_para(src) == src


def apply_para_exceptions(text: str) -> str:
    fix = user_fixes["para"]
    exceptions = [tag for tag in fix["exceptions"]["inside-tags"] if tag != "interwiki"]
    out = text
    for pat, repl in fix["replacements"]:
        out = textlib.replaceExcept(
            out, re.compile(pat, re.IGNORECASE), repl, exceptions
        )
    return out


def test_wikitable_cells_untouched():
    src = '{| class="wikitable"\n| Light Novel = 第一卷\n| Manga = 漫画\n|}\n'
    assert apply_para_exceptions(src) == src


def test_nested_wikitable_cells_untouched():
    src = (
        '{| class="outer"\n'
        "| 外层文字\n"
        '{| class="inner"\n'
        "| Light Novel = 内层\n"
        "|}\n"
        "| Light Novel = 外层\n"
        "| Manga = 外层漫画\n"
        "|}\n"
    )
    assert apply_para_exceptions(src) == src


def test_param_names_still_normalized():
    src = "{{Infobox character\n| Light Novel = [[小说:1卷]]\n| Manga = x\n}}\n"
    assert (
        apply_para(src)
        == "{{Infobox character\n| novel = [[小说:1卷]]\n| comic = x\n}}\n"
    )


# ------------------------------------------------------------ 多语言堆积参数拆分


def test_cram_basic_split():
    # en 搬运真实形态（小说:1卷）：Pages/Release Date 多语言堆积单行
    src = (
        "{{Infobox book\n| name = X\n"
        "| pages_ja = 292 (Japanese)<br>312 (Korean)<br>280 (Traditional Chinese)\n"
        "| date_ja = January 24, 2014 (Japanese)<br>March 2018 (Russian)"
        "<br>April 1, 2018 (Spanish)\n}}\n"
    )
    assert apply_para(src) == (
        "{{Infobox book\n| name = X\n"
        "| pages_ja = 292\n| pages_ko = 312\n| pages_zh_hant = 280\n"
        "| date_ja = 2014-01-24\n| date_ru = 2018-03\n| date_es = 2018-04-01\n}}\n"
    )


def test_cram_unnormalized_param_names():
    # en 原名参数先归一；en 原名模板本轮不拆（template 任务先归一名，下轮收敛）
    src = (
        "{{Re:Zero Light Novel Volumes| name = X\n"
        "|Pages = 292 (Japanese)<br>312 (Korean)\n}}\n"
    )
    assert apply_para(src) == (
        "{{Re:Zero Light Novel Volumes| name = X\n"
        "| pages_ja = 292 (Japanese)<br>312 (Korean)\n}}\n"
    )


def test_cram_glued_closing_braces():
    # 模板闭合 }} 与末行参数同行
    src = (
        "{{Infobox book\n| date_ja = 2014-01-24 (Japanese)<br>2016-07-19 (English)}}\n"
    )
    assert apply_para(src) == (
        "{{Infobox book\n| date_ja = 2014-01-24\n| date_en = 2016-07-19}}\n"
    )


def test_cram_duplicate_language_skipped():
    # 只有单一语种的多分册不需要拆语种。
    src = (
        "{{Infobox book\n"
        "| pages_ja = 15 (Part 1) (Japanese)<br>17 (Part 2) (Japanese)\n}}\n"
    )
    assert apply_para(src) == src


def test_cram_multilingual_preserves_parts_formats_and_continuations():
    src = (
        "{{Infobox book\n"
        "| pages_ja = 15 (Part 1) (Japanese)<br>17 (Part 2) (Japanese)"
        "<br>31 (Part 1) (English)<br>29 (Part 2) (English)\n"
        "| date_ja = 2020-02-21 (Japanese)<br>\n2021-01-19 (English/Physical)"
        "<br>2021-01-26 (English/Digital)<br> 2021-03-10 (Polish)\n"
        "| cover = [[A|B]]}}"
    )
    want = (
        "{{Infobox book\n"
        "| pages_ja = 15 (Part 1)<br>17 (Part 2)\n"
        "| pages_en = 31 (Part 1)<br>29 (Part 2)\n"
        "| date_ja = 2020-02-21\n"
        "| date_en = 2021-01-19 (Physical)<br>2021-01-26 (Digital)\n"
        "| date_pl = 2021-03-10\n| cover = [[A|B]]}}"
    )
    assert apply_para_exceptions(src) == want
    assert apply_para_exceptions(want) == want


@pytest.mark.parametrize(
    "value",
    [
        "A (Japanese)<br>B (English/Unknown)",
        "A (Japanese)<br>B (English)|other=C (Polish)",
        "A (Japanese)<br>B (English)\n附注",
        "A (Japanese)<br> (English)",
    ],
)
def test_cram_ambiguous_field_intact(value):
    src = "{{Infobox book\n| date_ja = " + value + "\n| cover = X\n}}"
    assert apply_para_exceptions(src) == src


def test_inline_deprecated_parameter_preserves_its_neighbours():
    src = (
        "{{Infobox character\n| voice_en = X| age = 26<br>25| name_ja_romaji =Tonu}}\n"
        "{{Infobox book|name=A|next=B\n| cover = C}}\n"
        "{{Infobox anime|previous=A|next=B|age=C}}\n"
        "{{Note|name_ja_romaji=keep}} [[X|next=keep]]"
    )
    want = (
        "{{Infobox character\n| voice_en = X| age = 26<br>25}}\n"
        "{{Infobox book|name=A\n| cover = C}}\n"
        "{{Infobox anime|age=C}}\n"
        "{{Note|name_ja_romaji=keep}} [[X|next=keep]]"
    )
    assert apply_para_exceptions(src) == want
    assert apply_para_exceptions(want) == want


def test_cram_comma_month_year():
    src = "{{Infobox book\n| date_ja = 2015-12-22 (Japanese)<br>August, 2020 (Portuguese)\n}}\n"
    assert apply_para(src) == (
        "{{Infobox book\n| date_ja = 2015-12-22\n| date_pt = 2020-08\n}}\n"
    )


def test_cram_non_book_template_untouched():
    # game/bd/music 无 per-语言参数家族，纯语言括注堆积也不拆（拆了是死参数）
    src = (
        "{{Infobox game\n"
        "| date_ja = September 9, 2020 (Japanese)<br>May 12, 2023 (English)\n}}\n"
    )
    assert apply_para(src) == src


def test_cram_isbn_family():
    src = (
        "{{Infobox book\n"
        "| isbn_ja = 978-4-04-066208-4 (Japanese)<br>979-11-319-0098-7 (Korean)\n}}\n"
    )
    assert apply_para(src) == (
        "{{Infobox book\n"
        "| isbn_ja = 978-4-04-066208-4\n| isbn_ko = 979-11-319-0098-7\n}}\n"
    )


def test_cram_single_annotated_segment():
    # 单段带语言括注（无 <br>）：摘括注顺带归一日期
    src = "{{Infobox book\n| date_ja = April 28, 2021 (Japanese)\n}}\n"
    assert apply_para(src) == "{{Infobox book\n| date_ja = 2021-04-28\n}}\n"


def test_cram_idempotent():
    # 已拆分形态（zh 现行）不再匹配
    src = (
        "{{Infobox book\n| pages_ja = 292\n| pages_ko = 312\n"
        "| date_ja = 2014-01-24\n| date_ru = 2018-03\n}}\n"
    )
    assert apply_para(src) == src


def test_cram_unknown_language_skipped():
    # 语言表外的标注（区域/形态标注如 PAL）→ 整参数保守跳过
    src = (
        "{{Infobox book\n"
        "| date_ja = January 24, 2014 (Japanese)<br>August 2024 (PAL)\n}}\n"
    )
    assert apply_para(src) == src


def test_cram_language_aliases():
    # Indonesian 与简写/笔误别名（JP/Japenese/Potuguese/Portuguese-BR 均 en 实测）
    src = (
        "{{Infobox book\n"
        "| date_ja = 2014-01-24 (JP)<br>2021-05-05 (Indonesian)"
        "<br>2018-04-01 (Spanish)\n"
        "| pages_ja = 292 (Japenese)<br>280 (Potuguese)<br>300 (Portuguese-BR)\n}}\n"
    )
    assert apply_para(src) == (
        "{{Infobox book\n"
        "| date_ja = 2014-01-24\n| date_id = 2021-05-05\n| date_es = 2018-04-01\n"
        "| pages_ja = 292\n| pages_pt = 280\n| pages_pt_br = 300\n}}\n"
    )


def test_cram_non_language_annotations_untouched():
    # 同形异义：(Termination)/(BD)/(TV size) 不是语言括注
    for src in (
        "{{Infobox game\n| date_ja = September 9, 2020<br>May 12, 2023 (Termination)\n}}\n",
        "{{Infobox bd\n| number = ZMXZ-10651 (BD)<br>ZMBZ-10661 (DVD)\n}}\n",
        "{{Infobox music\n| length = 1:30 (TV size)<br>4:18 (Full version)\n}}\n",
    ):
        assert apply_para(src) == src


def test_cram_existing_param_preserved():
    # 人工已拆的 date_ko 保留人工值，拆分跳过该段
    src = (
        "{{Infobox book\n| date_ko = 2014-08-02（人工订正）\n"
        "| date_ja = January 24, 2014 (Japanese)<br>August 1, 2014 (Korean)\n}}\n"
    )
    assert apply_para(src) == (
        "{{Infobox book\n| date_ko = 2014-08-02（人工订正）\n"
        "| date_ja = 2014-01-24\n}}\n"
    )


@pytest.mark.parametrize("prefix", ["", "\n| title = 书", "\n  "])
def test_cram_respects_existing_inline_and_indented_targets(prefix):
    src = (
        "{{Infobox book" + prefix + "| date_en = manual\n"
        "| date_ja = A (Japanese)<br>B (English)\n}}\n"
    )
    assert apply_para(src) == src.replace("A (Japanese)<br>B (English)", "A")


def test_cram_nested_template_skipped():
    # 模板体内含嵌套模板 → 作用域正则不匹配，整体保守跳过
    src = (
        "{{Infobox book\n| name = {{R|X|Y}}\n"
        "| pages_ja = 292 (Japanese)<br>312 (Korean)\n}}\n"
    )
    assert apply_para(src) == src


# ------------------------------------------------------------ 删行边界与幂等


@pytest.mark.parametrize(
    ("src", "want"),
    [
        (
            "{{Infobox character\n| name_ja_romaji = Pūka}}\n",
            "{{Infobox character\n}}\n",
        ),
        (
            "{{Infobox character\n| name = A\n| name_ja_romaji = {{Foo|a=b}}}}\n",
            "{{Infobox character\n| name = A\n}}\n",
        ),
        (
            "{{Infobox character\n| name = A\n| name_ja_romaji = Pūka}}",
            "{{Infobox character\n| name = A\n}}",
        ),
        (
            "{{Infobox character\n| name = A\n| name_ja_romaji = Pūka",
            "{{Infobox character\n| name = A\n",
        ),
        (
            "{{Infobox character\r\n| name_ja_romaji = Pūka\r\n| name = A\r\n}}\r\n",
            "{{Infobox character\r\n| name = A\r\n}}\r\n",
        ),
        (
            "{{Infobox character\r\n| name_ja_romaji = Pūka}}\r\n",
            "{{Infobox character\r\n}}\r\n",
        ),
    ],
)
def test_romaji_glued_close_eof_and_crlf(src, want):
    out = apply_para(src)
    assert out == want
    assert apply_para(out) == out


def test_romaji_scope_and_tabs_unchanged_outside_character():
    for src in (
        "{{Infobox anime\n| name_ja_romaji = Pūka}}\n",
        "{{Infobox character2\n| name_ja_romaji = Pūka}}\n",
    ):
        assert apply_para(src) == src
    src = "{{Infobox character\n\t| \tname_ja_romaji\t= Pūka}}\n"
    assert apply_para(src) == "{{Infobox character\n}}\n"


@pytest.mark.parametrize("param", ["previous", "Previous", "next", "NEXT"])
def test_previous_next_inner_template_braces_eof(param):
    inner = "{{Foo|a=b}}"
    outer = "}}"
    base = "{{Infobox book\n| name = X\n"
    line = base + "| " + param
    cases = [
        (
            line + " = " + inner + " value\n| cover = X\n" + outer,
            base + "| cover = X\n" + outer,
        ),
        (line + " = " + inner + outer + "\n", base + outer + "\n"),
        (
            line + " = " + inner + "\n| cover = X\n" + outer,
            base + "| cover = X\n" + outer,
        ),
        (line + " = " + inner + outer, base + outer),
        (line + " =" + outer, base + outer),
        (line + " =\n", base),
        (line + " = \n| cover = X\n" + outer, base + "| cover = X\n" + outer),
        (line + " = X" + outer, base + outer),
        (line + " = X", base),
        (line + " = " + inner + " | cover = X" + outer, base + "| cover = X" + outer),
    ]
    for src, want in cases:
        out = apply_para(src)
        assert out == want
        assert apply_para(out) == out


def test_previous_next_crlf():
    crlf = chr(13) + chr(10)
    cases = [
        (
            [
                "{{Infobox book",
                "| name = X",
                "| previous = {{Foo|a=b}}",
                "| cover = X",
                "}}",
                "",
            ],
            ["{{Infobox book", "| name = X", "| cover = X", "}}", ""],
        ),
        (
            ["{{Infobox book", "| name = X", "| next = ", "| cover = X", "}}"],
            ["{{Infobox book", "| name = X", "| cover = X", "}}"],
        ),
        (
            ["{{Infobox book", "| name = X", "| next = {{Foo|a=b}}" + "}}"],
            ["{{Infobox book", "| name = X", "}}"],
        ),
        (
            ["{{Infobox book", "| name = X", "| next = {{Foo|a=b}}" + "}}", ""],
            ["{{Infobox book", "| name = X", "}}", ""],
        ),
        (
            ["{{Infobox book", "| name = X", "| next = v"],
            ["{{Infobox book", "| name = X", ""],
        ),
    ]
    for src_lines, want_lines in cases:
        out = apply_para(crlf.join(src_lines))
        assert out == crlf.join(want_lines)
        assert apply_para(out) == out


def test_caption1_reaches_caption_in_one_pass():
    src = "{{Infobox character\n| caption1 = 一\n| Caption1 = 二\n| Caption = 三\n}}\n"
    out = apply_para(src)
    assert (
        out
        == "{{Infobox character\n| caption = 一\n| caption = 二\n| caption = 三\n}}\n"
    )
    assert apply_para(out) == out


# ------------------------------------------------------------ 注释内假表格


def test_fake_table_in_comment_does_not_block_para_outside_table():
    src = "<!--\n{|\n-->\n<!-- {| -->\n{{Infobox character\n| Light Novel = A\n}}\n"
    assert apply_para(src) == (
        "<!--\n{|\n-->\n<!-- {| -->\n{{Infobox character\n| novel = A\n}}\n"
    )


def test_fake_table_close_in_comment_does_not_unprotect_real_table():
    src = (
        '{| class="wikitable"\n'
        "| <!-- |} -->\n"
        "| Light Novel = 内层\n"
        "|}\n"
        "| Light Novel = 表外\n"
    )
    out = apply_para_exceptions(src)
    assert out == (
        '{| class="wikitable"\n'
        "| <!-- |} -->\n"
        "| Light Novel = 内层\n"
        "|}\n"
        "| novel = 表外\n"
    )


def test_fake_table_open_in_comment_does_not_leak_depth_after_table():
    src = (
        '{| class="wikitable"\n'
        "<!--\n{|\n-->\n"
        "| Light Novel = 内层\n"
        "|}\n"
        "{{Infobox character\n| Light Novel = 表外\n}}\n"
    )
    out = apply_para_exceptions(src)
    assert out == (
        '{| class="wikitable"\n'
        "<!--\n{|\n-->\n"
        "| Light Novel = 内层\n"
        "|}\n"
        "{{Infobox character\n| novel = 表外\n}}\n"
    )


# ------------------------------------------------------------ R02 结构删参回归


@pytest.mark.parametrize("apply", [apply_para, apply_para_exceptions])
def test_multiline_nested_value_removed_whole_and_only_target(apply):
    src = (
        "{{Infobox anime\n| name = X\n"
        "| next = {{Link\n| target = B\n}}\n"
        "| cover = X\n}}\n"
    )
    want = "{{Infobox anime\n| name = X\n| cover = X\n}}\n"
    out = apply(src)
    assert out == want
    assert apply(out) == out


@pytest.mark.parametrize("apply", [apply_para, apply_para_exceptions])
def test_previous_multiline_nested_link_pipe_removed(apply):
    src = (
        "{{Infobox book\n"
        "| previous = {{Prev\n| link = {{Wrap|[[小说:1卷|第一卷]]}}\n}}\n"
        "| cover = Y\n}}\n"
    )
    assert apply(src) == "{{Infobox book\n| cover = Y\n}}\n"


def test_romaji_multiline_after_nested_template_removed_only_in_character():
    src = (
        "{{Infobox character\n| name = {{R|A|B}}\n"
        "| name_ja_romaji = {{Foo\n| x = 1\n}}\n| alias = Z\n}}\n"
    )
    want = "{{Infobox character\n| name = {{R|A|B}}\n| alias = Z\n}}\n"
    assert apply_para(src) == want
    anime = src.replace("Infobox character", "Infobox anime")
    assert apply_para(anime) == anime


@pytest.mark.parametrize("apply", [apply_para, apply_para_exceptions])
def test_disabled_and_keep_regions_preserved(apply):
    nowiki_src = (
        "<nowiki>\n| next = 原样示例\n</nowiki>\n{{Infobox anime\n| next = [[B]]\n}}\n"
    )
    assert apply(nowiki_src) == (
        "<nowiki>\n| next = 原样示例\n</nowiki>\n{{Infobox anime\n}}\n"
    )
    comment_src = (
        "<!--\n| previous = 注释示例\n-->\n{{Infobox anime\n| previous = [[A]]\n}}\n"
    )
    assert (
        apply(comment_src) == "<!--\n| previous = 注释示例\n-->\n{{Infobox anime\n}}\n"
    )
    keep_src = (
        "{{Infobox anime\n<!--as-is-->\n| next = 保留\n<!--/as-is-->\n"
        "| previous = 删除\n}}\n"
    )
    assert apply(keep_src) == (
        "{{Infobox anime\n<!--as-is-->\n| next = 保留\n<!--/as-is-->\n}}\n"
    )


@pytest.mark.parametrize("apply", [apply_para, apply_para_exceptions])
def test_uncertain_or_non_owning_params_left_untouched(apply):
    for src in (
        "| next = B\n}}\n",  # 片段缺外层模板上下文，无法确认所属模板
        "{{Infobox anime\n| next = {{Link\n| target = B\n| cover = X\n",  # 内层未闭合
        "{{Note\n| next = 内部\n}}\n",  # 非信息框模板自有参数
        "{{Infobox anime\n| foot = {{Sub\n| next = 内\n}}\n| cover = X\n}}\n",  # 内层参数非顶层
    ):
        assert apply(src) == src


def test_nested_same_name_in_non_target_param_kept():
    src = "{{Infobox anime\n| desc = {{Sub\n| next = 内\n}}\n| next = 外\n}}\n"
    want = "{{Infobox anime\n| desc = {{Sub\n| next = 内\n}}\n}}\n"
    assert apply_para(src) == want


def test_romaji_empty_and_disabled_and_nested_param_cases():
    # 空值正例（换行与贴尾 }} 两种）
    assert apply_para(
        "{{Infobox character\n| name_ja_romaji = \n| alias = A\n}}\n"
    ) == ("{{Infobox character\n| alias = A\n}}\n")
    assert apply_para("{{Infobox character\n| name_ja_romaji =}}\n") == (
        "{{Infobox character\n}}\n"
    )
    # 内层模板自有 name_ja_romaji（非 character 顶层参数）不删
    nested = (
        "{{Infobox character\n| sub = {{Infobox character\n| name_ja_romaji = 内\n}}\n"
        "| name_ja_romaji = 外\n}}\n"
    )
    # 外层与子框都有同名参数：两者的所属模板都是 Infobox character，均删各自顶层行；
    # 对照子框为普通模板时只删外层：
    sub_plain = (
        "{{Infobox character\n| sub = {{Note\n| name_ja_romaji = 内\n}}\n"
        "| name_ja_romaji = 外\n}}\n"
    )
    assert apply_para(sub_plain) == (
        "{{Infobox character\n| sub = {{Note\n| name_ja_romaji = 内\n}}\n}}\n"
    )
    assert (
        apply_para(nested)
        == "{{Infobox character\n| sub = {{Infobox character\n}}\n}}\n"
    )
    # 禁用标签内 name_ja_romaji 保留
    for tag in ("nowiki", "pre"):
        src = f"{{{{Infobox character\n<{tag}>\n| name_ja_romaji = 原样\n</{tag}>\n}}\n"
        assert apply_para(src) == src
        assert apply_para_exceptions(src) == src
