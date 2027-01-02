"""译名表（user-fixes.py translation fix）的离线一致性测试。

不触碰 wiki；pywikibot.fixes 导入时会把 user-fixes.py exec 进自己的
globals，因此 translation_name_rules 等名字直接从 pywikibot.fixes 取。
"""

import importlib
from collections import Counter
from itertools import pairwise
from random import Random
from typing import Any
from unittest.mock import Mock

import pytest
import regex as re
from repo_loader import load_module

fx = importlib.import_module("pywikibot.fixes")

# translation 机制定义在 user-fixes.py，由 pwb/pywikibot/fixes.py 末尾 exec 进
# 自己的 globals，静态检查不可见，故经 __dict__ 取。
p2st: Any = fx.__dict__["p2st"]
expand_class_pattern: Any = fx.__dict__["expand_class_pattern"]
translation_name_rules: list[tuple[str, str]] = fx.__dict__["translation_name_rules"]

# RULES 直接复用 re0_move 的构建结果，不再本地重复构造。
mv = load_module("re0_move", "src/scripts/re0_move.py")
RULES = mv.RULES
s2t: Any = fx.__dict__["s2t"]
t2s: Any = fx.__dict__["t2s"]


def normalize(title: str) -> str:
    """模拟 re0_move 的标题归一：顺序应用全部规则。"""
    for pat, name in RULES:
        title = pat.sub(lambda _, n=name: n, title)
    return title


def test_no_duplicate_names():
    dup = [k for k, v in Counter(translation_name_rules).items() if v > 1]
    assert not dup, f"translation_name_rules 存在重复条目: {dup}"


def test_standard_names_stable_under_full_rule_chain():
    """标准名不能在标题规则链中被其他名字或别名二次改写。"""
    bad = [(n, normalize(n)) for _, n in translation_name_rules]
    bad = [(std, out) for std, out in bad if out != std]
    assert not bad, f"以下标准名会被规则链二次改写（死规则）: {bad}"


def test_beatrice_normalizes_to_official_name():
    """回归：「贝阿托莉丝」由 manual 表归一到官方简中「碧翠丝」。"""
    assert normalize("贝阿托莉丝") == "碧翠丝"
    assert normalize("貝阿托莉絲") == "碧翠丝"


def test_fix_replaces_only_substantive_aliases():
    """正文替换只改写与标准名有实质差异的别名；仅繁简差异的写法不改写。

    繁简写法由 MediaWiki 简繁转换负责显示层归一（链接亦自动解析到简体页），
    源码层归一毫无收益，只会误伤与繁体同形的日文（聖域/神龍/加護 等整类）。
    """
    replacements: Any = fx.fixes["translation"]["replacements"]
    new = "碧翠絲"  # 繁体写法：不改写
    for old, repl in replacements:
        new = re.compile(old).sub(repl, new)
    assert new == "碧翠絲"
    for text, want in [
        ("贝阿托莉丝", "碧翠丝"),  # 实质别名：归一
        ("貝阿托莉絲", "碧翠丝"),  # 实质别名的繁体：归一（MediaWiki 转换产不出标准名）
        ("聖域是第四章的舞台", "聖域是第四章的舞台"),  # 繁体写法：不改写
        ("库鲁刚", "库尔干"),  # 音位字符类别名：归一
    ]:
        for old, repl in replacements:
            text = re.compile(old).sub(repl, text)
        assert text == want


def test_nekoquote_ja_fields_protected():
    """NekoQuote 月表的日文原文字段（jq/jt Lua 字符串）不被归一，中文字段正常归一。"""
    from pywikibot import textlib

    fix: Any = fx.fixes["translation"]
    # inside 异常是字符串（replace.py 自行编译）；textlib 里 str 是类别名，须先编译
    exceptions = [re.compile(p) for p in fix["exceptions"]["inside"]]
    text = 'q = "死神加護与贝阿托莉丝",\n        jq = "死神加護の傷とベアトリスを負っている",'
    for old, repl in fix["replacements"]:
        text = textlib.replaceExcept(
            text, re.compile(old), repl, exceptions, caseInsensitive=True
        )
    # q（中文字段）：实质别名归一；繁简差异写法不改写（MediaWiki 转换负责显示）
    assert 'q = "死神加護与碧翠丝"' in text
    assert 'jq = "死神加護の傷とベアトリスを負っている"' in text


def test_ja_kana_runs_protected():
    """含假名的 CJK 连段按日文语境整段保护，实质别名在其中也不归一。

    仅繁简差异的写法已由 _AltSub 的 t2s 判等不改写（本正则对它们是冗余保护）；
    本正则兜的是实质别名出现在日文里的情况（最優紀行/王選前日譚 类）。
    纯汉字日文引用（无假名可探测）不在此机制覆盖，靠 as-is 注释。
    """
    from pywikibot import textlib

    fix: Any = fx.fixes["translation"]
    exceptions = [re.compile(p) for p in fix["exceptions"]["inside"]]

    def apply(text):
        for old, repl in fix["replacements"]:
            text = textlib.replaceExcept(
                text, re.compile(old), repl, exceptions, caseInsensitive=True
            )
        return text

    # 日文卷名括号（误伤实例：聖域と強欲の魔女 曾被归一成 圣域と）
    ja_title = "(Ｒｅ：ゼロから始める異世界生活 第四章 聖域と強欲の魔女 14)"
    assert apply(ja_title) == ja_title
    # {{R}} 的日文原名参数
    r_ja = "{{R|视风加护||風見の加護|Kazami no Kago}}"
    assert apply(r_ja) == r_ja
    # 实质别名在假名连段内同样被兜住（日文书名）
    assert apply("（アナスタシアの最優紀行）") == "（アナスタシアの最優紀行）"
    # 顿号连通日文名内部枚举（水門都市残留組、プリステラ復興日誌 类误伤实例）
    ja_enum = "（水門都市残留組、プリステラ復興日誌）"
    assert apply(ja_enum) == ja_enum
    # 中文行文里的实质别名照常归一（含假名连段外的部分不受保护影响）
    assert apply("库鲁刚登场，与贝阿托莉丝会合") == "库尔干登场，与碧翠丝会合"
    # 实质别名的简体写法在中文行文里归一
    assert apply("最优纪行是EX4") == "最优秀纪行是EX4"


def test_nekoquote_aliases_normalize():
    """回归：语录管线引入的译名变体归一（斯巴鲁/路易/碧翠子/记忆回廊/地狱狙击）。"""
    assert normalize("斯巴鲁") == "昴"
    assert (
        normalize("菜月·斯巴鲁") == "菜月昴"
    )  # 斯巴鲁 别名精确对先跑，名字规则收尾归一到底
    assert (
        normalize("法茨巴尔穆六世") == "法茨巴尔穆六世"
    )  # 回归：茨巴尔 不得误判为斯巴鲁
    assert normalize("路易·阿内芙") == "鲁伊·阿内芙"
    assert normalize("碧翠子") == "贝亚子"
    assert normalize("贝阿子") == "贝亚子"
    assert normalize("貝亞子") == "贝亚子"
    assert normalize("记忆的回廊") == "记忆回廊"
    assert normalize("地狱狙击") == "Hell's snipe"


translations = load_module("translations", "translations.py")
ENTRIES = list(translations.ENTRIES)


def test_reconciled_names_keep_source_identity():
    names = {(e.en, e.ja): e.std for e in ENTRIES if e.en and e.ja}
    expected = {
        ("Mild", "ミルド"): "米尔德",
        ("Milde", "ミルデ"): "米尔蒂",
        ("Marcos", "マーコス"): "马科斯",
        ("Conwood", "コンウッド"): "康伍德",
        ("Melahau", "メラハウ"): "梅拉哈乌",
        ("Farsale", "ファルセイル"): "法赛鲁",
        ("Cadner", "カドナー"): "卡德纳",
        ("Halibel", "ハリベル"): "哈利贝尔",
        ("Grimm", "グリム"): "古力姆",
        ("Fauzen", "ファウゼン"): "法乌塞",
        ("Veltol", "ベルトール"): "拜耳托尔",
        ("Zabinel", "ザビーネル"): "沙比奈尔",
        ("Yaktol", "ヤクトル"): "亚克托",
        ("Alviero", "アルビエロ"): "阿尔比埃罗",
        ("Holstoy", "ホルストイ"): "霍尔斯特",
        ("Fondalfon", "フォンダルフォン"): "冯达尔枫",
        ("Lyulyre", "リュリーレ"): "留利来",
        ("Rental Goa", "レンタル・ゴーア"): "租借的·戈亚",
        ("Create Ice Road", "くりえいと・あいすろーど"): "Create ice road",
        ("Hell's Snipe", "ヘルズ・スナイプ"): "Hell's snipe",
        ("Dimension Gate", "ディメンジョン・ゲート"): "Dimension gate",
        ("Jesus Scissors Hellfire-form", "ジーザス・シザース・ヘルファイアフォーム"): (
            "圣人巨钳地狱火形态"
        ),
    }
    assert {key: names[key] for key in expected} == expected


def apply_translation(text):
    from pywikibot import textlib

    fix: Any = fx.fixes["translation"]
    exceptions = ["keep", *(re.compile(p, re.I) for p in fix["exceptions"]["inside"])]
    for old, repl in fix["replacements"]:
        text = textlib.replaceExcept(text, re.compile(old, re.I), repl, exceptions)
    return text


def test_three_idiots_title_keeps_part_and_original():
    old = "三傻同行！诅咒的女神像篇"
    new = "三笨蛋出发！被诅咒的女神像篇"
    for part in "前中后":
        suffix = f"（{part}篇）"
        source = f"小说:{old}{suffix}"
        target = f"小说:{new}{suffix}"
        assert mv.resolve_move(source) == (target, None)
        assert mv.resolve_move(target) == (None, None)
        assert apply_translation(f"[[{source}|{old}]]") == f"[[{target}|{new}]]"
    assert apply_translation("三傻同行！ 被诅咒的女神像篇") == new
    original = f"<!--as-is-->{old}<!--/as-is-->\n[[File:{old}.jpg]]"
    assert apply_translation(original) == original


def test_character_names_keep_source_text():
    assert apply_translation("霍基·马尔修波") == "霍吉·马尔修波"
    text = "Reborn was reborn. [[en:Reborn]]\n| name_ja = リボーン"
    assert apply_translation(text) == text


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("流丽连", "留利来"),
        ("琉璃泪", "留利来"),
        ("流丽丽", "留利来"),
        ("租借·唤火", "租借的·戈亚"),
        ("创造·冰之道路", "Create ice road"),
        ("地狱·狙击", "Hell's snipe"),
        ("地狱狙击", "Hell's snipe"),
        ("地狱•狙击", "Hell's snipe"),
        ("圣钳·地狱火形态", "圣人巨钳地狱火形态"),
    ],
)
def test_term_aliases_in_titles_and_prose(old, new):
    for variant in {old, s2t(old)}:
        assert mv.resolve_move(f"术语:{variant}") == (f"术语:{new}", None)
        assert apply_translation(variant) == new
    assert apply_translation(new) == new
    assert mv.resolve_move(f"术语:{new}") == (None, None)


def test_term_aliases_keep_other_meanings_and_long_names():
    text = (
        "唤火、乌尔·唤火、阿尔·唤火、戈亚、冰道、冰之道路、次元之门、维度门、大钳、巨钳。"
        "无限地狱狙击、无限地狱·狙击、無限地獄狙擊、Infinite hell's snipe、Infinite Hell's Snipe。"
        "无限·地狱·狙击、Infinite Hells snipe、[[File:DimensionGate.png]]、"
        "[[File:Shaula - Infinite Hell's Snipe.gif]]、<!--as-is-->琉璃泪<!--/as-is-->"
    )
    assert apply_translation(text) == text
    for term in ("无限地狱狙击", "无限地狱·狙击", "Infinite hell's snipe", "次元之门"):
        assert mv.resolve_move(f"术语:{term}") == (None, None)
    assert apply_translation("技能名Hells snipe、空间扭曲的名称DimensionGate。") == (
        "技能名Hell's snipe、空间扭曲的名称Dimension gate。"
    )
    other = "OtherDimensionGate、DimensionGateway"
    assert apply_translation(other) == other


def test_english_terms_keep_japanese_but_not_repeated_ruby(monkeypatch):
    from src.tools.audit_translation_log import _build_replay

    src = (
        "{{R|创造·冰之道路|Create·Ice·Road|くりえいと·あいすろーど||}}，"
        "[[角色:夏乌拉#能力|{{R|地狱·狙击|Hell's Snipe|ヘルズ·スナイプ|Heruzu Sunaipu}}]]，"
        "{{R|租借·唤火|Rental Goa}}，{{R|流丽丽||リュリーレ|}}"
    )
    want = (
        "{{R|Create ice road||くりえいと·あいすろーど||}}，"
        "[[角色:夏乌拉#能力|{{R|Hell's snipe||ヘルズ·スナイプ|Heruzu Sunaipu}}]]，"
        "{{R|租借的·戈亚|Rental Goa}}，{{R|留利来||リュリーレ|}}"
    )
    actual, _ = _real_bot_translate(monkeypatch, src)
    assert actual == want
    replay = _build_replay()
    assert replay(src) == replay(want) == want
    other = "{{R|Create ice road|Ice Road|くりえいと}} {{R|Elf|Elf|エルフ|}}"
    assert replay(other) == other


def test_spell_apostrophe_survives_lua_quotes(monkeypatch):
    from src.nekoquote.lua_table import field_value, parse_table
    from src.nekoquote.pull_wiki import rule_only_tq_replay

    src = (
        "local p = {}\np.list = { { jt = 'ヘルズ・スナイプ', jq = '地狱狙击', "
        "t = '地狱·狙击', q = \"地狱狙击\", src = '2026-04-29' } }\nreturn p\n"
    )
    actual, _ = _real_bot_translate(monkeypatch, src, title="Module:NekoQuote/2026-04")
    fields, _ = parse_table(actual)[0]
    assert field_value(fields, "t") == field_value(fields, "q") == "Hell's snipe"
    assert rule_only_tq_replay(src, actual)


QUALIFIED_NAMES = [
    ("米尔德·阿拉姆", "米尔蒂·阿拉姆"),
    ("米路德·阿拉姆", "米尔蒂·阿拉姆"),
    ("格林·法先", "古力姆·法乌塞"),
    ("格林·法乌塞", "古力姆·法乌塞"),
    ("古力姆·法先", "古力姆·法乌塞"),
    ("格林·法乌泽", "古力姆·法乌塞"),
    ("卡罗尔·法先", "卡罗尔·法乌塞"),
]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        *QUALIFIED_NAMES,
        ("马可仕·吉尔达库", "马科斯·吉尔达克"),
        ("库乌德·梅拉乌", "康伍德·梅拉哈乌"),
        ("康吾德·梅拉浩", "康伍德·梅拉哈乌"),
        ("法尔塞路·卢克尼卡", "法赛鲁·卢克尼卡"),
        ("法赛尔", "法赛鲁"),
        ("艾佐·加德纳", "埃佐·卡德纳"),
        ("赫鲁贝尔", "哈利贝尔"),
        ("贝尔托尔·阿斯特雷亚", "拜耳托尔·阿斯特雷亚"),
        ("贝尔托", "拜耳托尔"),
        ("杰比聂尔", "沙比奈尔"),
        ("雅克托尔·苏文", "亚克托·苏文"),
        ("阿尔维里奥·尤克历乌斯", "阿尔比埃罗·尤克历乌斯"),
        ("格拉姆达特·赫鲁斯特伊", "格拉姆达特·霍尔斯特"),
        ("贝尔斯特兹·冯达尔冯", "贝尔斯特兹·冯达尔枫"),
        ("提比·帕尔巴顿", "缇碧·帕尔巴顿"),
    ],
)
def test_reconciled_names_in_titles_and_prose(old, new):
    for variant in {old, s2t(old)}:
        assert mv.resolve_move(f"角色:{variant}/图库") == (f"角色:{new}/图库", None)
        # 正文保留未改名的繁体段，标题则整题转简。
        assert t2s(apply_translation(variant)) == new
    assert apply_translation(old) == new
    assert mv.resolve_move(f"角色:{new}") == (None, None)
    assert apply_translation(new) == new


QUALIFIED_TITLES = [
    ("角色:米尔多" + suffix, "角色:米尔德" + suffix)
    for suffix in ("", "/图库", "/猫语")
]

QUALIFIED_PROSE = [
    ("大罪司教，代表贪欲", "大罪司教，代表强欲"),
    ("大罪司教，代表貪欲", "大罪司教，代表强欲"),
    ("[[角色:米尔多|米尔多]]", "[[角色:米尔德|米尔德]]"),
    ("[[角色:米尔德|米尔多]]", "[[角色:米尔德|米尔德]]"),
    ("[[角色:米爾多/图库]]", "[[角色:米尔德/图库]]"),
    ("[[角色:米尔多|Custom-nav-Mild]]", "[[角色:米尔德|Custom-nav-Mild]]"),
    ("[[角色:米尔德·阿拉姆|米尔德]]", "[[角色:米尔蒂·阿拉姆|米尔蒂]]"),
    ("[[角色:米尔蒂·阿拉姆|米尔德]]", "[[角色:米尔蒂·阿拉姆|米尔蒂]]"),
    ("[[角色:米尔蒂·阿拉姆|米路德]]", "[[角色:米尔蒂·阿拉姆|米尔蒂]]"),
    ("[[角色:格林·法先|格林]]", "[[角色:古力姆·法乌塞|古力姆]]"),
    ("[[角色:格林·法先|格林·莱蒙蒂斯]]", "[[角色:古力姆·法乌塞|古力姆·莱蒙蒂斯]]"),
    ("[[角色:古力姆·法乌塞|格林]]", "[[角色:古力姆·法乌塞|古力姆]]"),
]


@pytest.mark.parametrize(("old", "new"), QUALIFIED_PROSE)
def test_context_disambiguates_alias_in_prose(old, new):
    assert apply_translation(old) == new
    assert apply_translation(new) == new


def test_mild_and_milde_do_not_steal_each_others_links():
    text = "[[角色:米尔多|Mild]]、米尔德和米路德；[[角色:米尔德·阿拉姆|村长]]"
    assert apply_translation(text) == (
        "[[角色:米尔德|Mild]]、米尔德和米路德；[[角色:米尔蒂·阿拉姆|村长]]"
    )
    assert apply_translation("米爾黛村长") == "米尔蒂村长"
    assert apply_translation("米尔德村长和米尔德") == "米尔蒂村长和米尔德"
    table = "*米尔多=><!--as-is-->米爾德<!--/as-is-->;\n*米尔德=><!--as-is-->米爾黛<!--/as-is-->;"
    assert apply_translation(table) == table
    for old, new in QUALIFIED_TITLES:
        assert mv.resolve_move(old) == (new, None)
        assert mv.resolve_move(new) == (None, None)
    for title in (
        "角色:米尔德",
        "角色:米路德",
        "角色:米尔多·阿拉姆",
        "小说:弗拉米尔多次来访",
        "喜欢的角色:米尔多",
    ):
        assert mv.resolve_move(title) == (None, None)
        assert apply_translation(title) == title


def test_aliases_respect_word_boundaries_and_protected_text():
    text = (
        "格林童话、格林、法先；想办法先走，按老方法先做。请他提比较好。"
        "安娜塔西亚无尽的贪欲、大罪司教的贪欲。"
        "不可视的手掌、不可视的手臂、眼睛看不见的手、像被看不见的手推动。\n"
        "| name_ja = 格林·法先\n"
        "<!--as-is-->米爾黛·阿拉姆、格林·法先、最優紀行<!--/as-is-->\n"
        "[[File:马可仕头像.png|马可仕]]"
    )
    assert apply_translation(text) == text.replace("|马可仕]]", "|马科斯]]")
    for phrase in ("看不见的手", "不可视的手"):
        unrelated = f"[[术语:手|{phrase}]]、{{{{Q|{phrase}|手}}}}"
        assert apply_translation(unrelated) == unrelated
        assert mv.resolve_move(f"术语:{phrase}") == ("术语:不可视之手", None)
        assert (
            apply_translation(f"[[{phrase}|{phrase}]]") == "[[不可视之手|不可视之手]]"
        )
        assert apply_translation(f"[[术语:{phrase}|{phrase}]]") == (
            "[[术语:不可视之手|不可视之手]]"
        )


def entry_order_key(e):
    """人工维护顺序：英文原名（忽略大小写）字典序，空英文名按标准名收尾。"""
    return (not e.en, e.en.casefold(), e.std)


def test_entries_sorted_by_english_name():
    bad = next(
        (
            (i, a.std, b.std)
            for i, (a, b) in enumerate(pairwise(ENTRIES))
            if entry_order_key(a) > entry_order_key(b)
        ),
        None,
    )
    assert bad is None, f"ENTRIES 在索引 {bad[0]} 处逆序: {bad[1]} -> {bad[2]}"


def test_translation_rules_order_independent():
    """重排数据不得改变正文替换与标题归一消费的派生规则。"""
    build = fx.__dict__.get("_build_translation_rules")
    assert build is not None, "译名规则装配应提供可独立测试的纯函数"
    expected = build(ENTRIES)
    shuffled = ENTRIES.copy()
    Random(0).shuffle(shuffled)
    permutations = [
        list(reversed(ENTRIES)),
        sorted(ENTRIES, key=lambda e: e.std),
        shuffled,
    ]
    for entries in permutations:
        assert build(entries) == expected


def test_literal_parentheses_survive_alternation(monkeypatch):
    import runpy

    from repo_loader import REPO_ROOT

    entries = [
        translations.Entry(std="甲", aliases=("丙(丁)",)),
        translations.Entry(std="乙(二)", aliases=("(?<!字)[伍五](号)",)),
        translations.Entry(std="后项", aliases=("末项",)),
    ]
    monkeypatch.setattr(translations, "ENTRIES", entries)
    rules = runpy.run_path(str(REPO_ROOT / "user-fixes.py"), init_globals={"fixes": {}})
    text = "丙(丁) 丙:丁) 乙(二) 字五号 伍号 末项"
    for old, replacement in rules["fixes"]["translation"]["replacements"]:
        text = re.sub(old, replacement, text)
    assert text == "甲 丙:丁) 乙(二) 字五号 乙(二) 后项"


def test_entries_no_duplicate_names():
    dup = [k for k, v in Counter(e.std for e in ENTRIES).items() if v > 1]
    assert not dup, f"ENTRIES 存在重名条目: {dup}"


def test_entries_no_duplicate_english_names():
    """同一英文原名只能对应一个标准译名条目。"""
    dup = [k for k, v in Counter(e.en for e in ENTRIES if e.en).items() if v > 1]
    assert not dup, f"ENTRIES 存在重复英文原名: {dup}"


def test_entries_no_duplicate_japanese_names():
    """同一日文原名只能对应一个标准译名条目。"""
    dup = [k for k, v in Counter(e.ja for e in ENTRIES if e.ja).items() if v > 1]
    assert not dup, f"ENTRIES 存在重复日文原名: {dup}"


def test_ja_en_name_granularity_matches():
    """日文与英文须同为短名或全名，不得用全名原文给短名条目作注解。"""
    bad = [
        (e.std, e.ja, e.en)
        for e in ENTRIES
        if e.en and "·" in e.ja and len(e.ja.split("·")) != len(e.en.split())
    ]
    assert not bad, f"以下条目的日英姓名段数不一致: {bad}"


def standalone_forms(alias, std):
    """正向断言限定的写法须有可执行的上下文用例，不能剥掉断言当作裸别名。"""
    for form in expand_class_pattern(alias) or {alias}:
        if ("(?=" not in alias and "(?<=" not in alias) or re.fullmatch(alias, form):
            yield form
            continue
        assert any(
            match.group() == form and std in new
            for old, new in QUALIFIED_NAMES + QUALIFIED_PROSE + QUALIFIED_TITLES
            for match in re.finditer(alias, old)
        ), (alias, form, std)


def test_aliases_no_collision():
    """别名：不重复登记、不撞任何标准名。

    带字符类写法的别名不抽取代表形，展开全部组合逐个检测。
    """
    names = {e.std for e in ENTRIES}
    seen = {}
    bad = []
    for e in ENTRIES:
        for a in e.aliases:
            for f in standalone_forms(a, e.std):
                if f == e.std:
                    continue  # pattern 覆盖本家标准名（如音位类含标准拼写），非碰撞
                if f in names:
                    bad.append(f"{f}（{e.std} 的别名）撞标准名")
                if f in seen:
                    bad.append(f"{f} 重复登记于 {seen[f]} 与 {e.std}")
                seen[f] = e.std
    assert not bad, bad


def test_aliases_normalize_to_entry_name():
    """别名经完整规则链必须归一到所属条目名（否则规则间互相覆盖）。

    模板目标条目（{{Ringa}}/{{Elf}}）的别名在标题归一里被 {{ 过滤
    是正确行为（标题不能含模板），不在此断言覆盖；其正文归一由
    fixes 替换链保证。
    """

    bad = [
        (f, e.std, normalize(f))
        for e in ENTRIES
        if "{{" not in e.std
        for a in e.aliases
        for f in standalone_forms(a, e.std)
        if normalize(f) != e.std
    ]
    assert not bad, f"以下别名未归一到条目名: {bad}"


def test_aliases_and_traditional_forms_normalize_via_move():
    """标题归一先 t2s 后，别名原形及其繁体形态也必须落到所属标准名。"""
    bad = []
    for e in ENTRIES:
        if "{{" in e.std:
            continue
        for a in e.aliases:
            for f in standalone_forms(a, e.std):
                for variant in {f, s2t(f)}:
                    got = mv.resolve_move(variant)
                    if variant == e.std:
                        ok = got in [(None, None), (e.std, None)]
                    else:
                        ok = got == (e.std, None)
                    if not ok:
                        bad.append((variant, e.std, got))
    assert not bad, f"以下标题形态未归一到条目名: {bad}"


def test_all_entry_names_stable_under_full_rule_chain():
    """所有条目名（含 fuzzy=False）在完整规则链下幂等。"""
    bad = [(e.std, normalize(e.std)) for e in ENTRIES if normalize(e.std) != e.std]
    assert not bad, f"以下条目名会被规则链二次改写: {bad}"


@pytest.mark.parametrize(
    ("text", "want"),
    [
        (
            "| name_ja = 库鲁刚\n| name = 贝阿托莉丝\n",
            "| name_ja = 库鲁刚\n| name = 碧翠丝\n",
        ),
        (
            (
                "{{Infobox character|name_ja = [[库鲁刚|贝阿托莉丝]]{{Foo|库鲁刚|a=b}}"
                " | name = 贝阿托莉丝 | caption = 库鲁刚}}"
            ),
            (
                "{{Infobox character|name_ja = [[库鲁刚|贝阿托莉丝]]{{Foo|库鲁刚|a=b}}"
                " | name = 碧翠丝 | caption = 库尔干}}"
            ),
        ),
        (
            r"{{Infobox|name_ja={{Foo|[[库鲁刚|贝阿托莉丝]]|x=1}}|name=贝阿托莉丝}}",
            r"{{Infobox|name_ja={{Foo|[[库鲁刚|贝阿托莉丝]]|x=1}}|name=碧翠丝}}",
        ),
        (
            "| name_ja = {{Foo|贝阿托莉丝}} | alias = 贝阿托莉丝\r\n",
            "| name_ja = {{Foo|贝阿托莉丝}} | alias = 碧翠丝\r\n",
        ),
        (
            "{{Infobox|name_ja=|name=贝阿托莉丝}}",
            "{{Infobox|name_ja=|name=碧翠丝}}",
        ),
        (
            "| name_ja_romaji = 贝阿托莉丝",
            "| name_ja_romaji = 碧翠丝",
        ),
    ],
)
def test_inline_name_ja_protects_value_only(text, want):
    assert apply_translation(text) == want
    assert apply_translation(want) == want


@pytest.mark.parametrize(
    ("text", "want"),
    [
        (
            (
                'q = "贝阿托莉丝",\n'
                "jq = '库鲁刚\\'的贝阿托莉丝', -- 贝阿托莉丝\n"
                'jt = "贝阿托莉丝的\\"库鲁刚",'
            ),
            (
                'q = "碧翠丝",\n'
                "jq = '库鲁刚\\'的贝阿托莉丝', -- 碧翠丝\n"
                'jt = "贝阿托莉丝的\\"库鲁刚",'
            ),
        ),
        (
            r"jt = '贝阿托莉丝\\', jq = '库鲁刚'",
            r"jt = '贝阿托莉丝\\', jq = '库鲁刚'",
        ),
        (
            # 转义反斜杠不吞掉真实收尾引号，行内相邻中文字段照常归一
            r"jt = '贝阿托莉丝\\', t = '库鲁刚'",
            r"jt = '贝阿托莉丝\\', t = '库尔干'",
        ),
        (
            r"jt = '贝阿托莉丝\\'," + "\n" + r'jq = "库鲁刚", -- 贝阿托莉丝',
            r"jt = '贝阿托莉丝\\'," + "\n" + r'jq = "库鲁刚", -- 碧翠丝',
        ),
        (
            "  JT\t=\t'贝阿托莉丝' , jqx = \"库鲁刚\"",
            "  JT\t=\t'贝阿托莉丝' , jqx = \"库尔干\"",
        ),
    ],
)
def test_lua_jq_jt_single_double_quotes_and_escapes(text, want):
    assert apply_translation(text) == want


@pytest.mark.parametrize(
    ("mixed", "want"),
    [
        ("贝阿托莉絲", "碧翠丝"),
        ("貝阿托莉丝", "碧翠丝"),
        ("貝阿托莉絲", "碧翠丝"),
        ("库鲁刚", "库尔干"),
        ("庫魯刚", "库尔干"),
        ("库魯刚", "库尔干"),
    ],
)
def test_plain_alias_mixed_script_matches_p2st_contract(mixed, want):
    assert apply_translation(mixed) == want
    assert apply_translation(want) == want


def _real_bot_translate(monkeypatch, text, title="普通页"):
    from test_fork_maintenance import replace_bot

    bot = replace_bot(monkeypatch, "translation", always=True)
    bot.treat(Mock(title=Mock(return_value=title), text=text))
    if bot.userPut.called:
        return (
            bot.userPut.call_args.args[2],
            bot.userPut.call_args.kwargs["summary"],
        )
    return text, ""


@pytest.mark.parametrize(
    ("term", "tpl"),
    [
        ("凛果", "{{Ringa}}"),
        ("精灵", "{{Seirei or Elf}}"),
        ("妖精", "{{Yousei or Elf}}"),
    ],
)
@pytest.mark.parametrize(
    ("wrap", "want_fn"),
    [
        (lambda t: "正文" + t, lambda t, tpl: "正文" + tpl),
        (lambda t: f"[[{t}]]", lambda t, tpl: f"[[{t}]]"),
        (lambda t: f"[[{t}|显示]]", lambda t, tpl: f"[[{t}|显示]]"),
        (lambda t: f"[[{t}|{t}]]", lambda t, tpl: f"[[{t}|{tpl}]]"),
        (lambda t: f"[[{t}#章节]]", lambda t, tpl: f"[[{t}#章节]]"),
        (lambda t: "{{" + t + "}}", lambda t, tpl: "{{" + t + "}}"),
        (lambda t: "{{" + t + "|x}}", lambda t, tpl: "{{" + t + "|x}}"),
        (lambda t: "{{  " + t + "  |x}}", lambda t, tpl: "{{  " + t + "  |x}}"),
        (
            lambda t: "{{Template:" + t + "|x}}",
            lambda t, tpl: "{{Template:" + t + "|x}}",
        ),
        (lambda t: "{{模板:" + t + "}}", lambda t, tpl: "{{模板:" + t + "}}"),
        (lambda t: "{{subst:" + t + "|x}}", lambda t, tpl: "{{subst:" + t + "|x}}"),
        (lambda t: "{{Foo|" + t + "}}", lambda t, tpl: "{{Foo|" + tpl + "}}"),
    ],
)
def test_template_targets_skip_link_target_and_template_name(
    monkeypatch, term, tpl, wrap, want_fn
):
    from src.tools.audit_translation_log import _build_replay

    src = wrap(term)
    want = want_fn(term, tpl)
    replay = _build_replay(Counter())
    got, _ = _real_bot_translate(monkeypatch, src)
    assert got == want
    assert replay(src) == got
    assert replay(got) == got


def test_template_targets_preserve_plain_link_rewrites_and_body(monkeypatch):
    src = (
        "[[凛果]] [[库鲁刚]] [[贝阿托莉丝|凛果]] {{凛果}} {{库鲁刚|x}} "
        "{{精灵|贝阿托莉丝}} {{Foo|精灵}} 正文凛果和精灵、妖精。"
    )
    want = (
        "[[凛果]] [[库尔干]] [[碧翠丝|{{Ringa}}]] {{凛果}} {{库尔干|x}} "
        "{{精灵|碧翠丝}} {{Foo|{{Seirei or Elf}}}} 正文{{Ringa}}和{{Seirei or Elf}}、{{Yousei or Elf}}。"
    )
    counts: Counter[str] = Counter()
    from src.tools.audit_translation_log import _build_replay as build_replay

    replay = build_replay(counts)
    got, summary = _real_bot_translate(monkeypatch, src)
    assert got == want
    assert replay(src) == got
    assert replay(got) == got
    # 计数只统计真正发生的替换，不含被跳过的链接目标/模板名
    assert counts["{{Ringa}}"] == 2
    assert counts["{{Seirei or Elf}}"] == 2
    assert counts["{{Yousei or Elf}}"] == 1
    assert "-凛果 +{{Ringa}}" in summary

    # 仅链接目标命中时不产生编辑、不泄漏摘要词对到下一页
    only_target = "[[凛果]] {{精灵}} [[妖精]]"
    got2, summary2 = _real_bot_translate(monkeypatch, only_target)
    assert got2 == only_target and summary2 == ""
    assert replay(only_target) == only_target


def test_template_targets_unclosed_structures_do_not_swallow_body(monkeypatch):
    from src.tools.audit_translation_log import _build_replay

    replay = _build_replay(Counter())
    for src in (
        "[[未闭合链接\n正文精灵和妖精",
        "{{未闭合模板\n正文精灵和妖精",
        "<!-- 假链接 [[ --> 正文精灵和妖精",
    ):
        got, _ = _real_bot_translate(monkeypatch, src)
        assert got == replay(src)
        assert got != src
        assert got.startswith(
            ("[[未闭合链接\n", "{{未闭合模板\n", "<!-- 假链接 [[ --> ")
        )
        assert "正文{{Seirei or Elf}}和{{Yousei or Elf}}" in got


@pytest.mark.parametrize("level", [0, 1, 2, 3])
@pytest.mark.parametrize("layout", ["multiline", "inline"])
def test_lua_jq_jt_long_bracket_protected_tq_normalized(monkeypatch, level, layout):
    from src.nekoquote import build, pull_wiki
    from src.nekoquote.lua_table import field_value
    from src.tools.audit_translation_log import _build_replay

    q = "[" + "=" * level + "["
    # 内嵌低等级闭合符：对当前等级只是普通文本，不得提前截断保护范围
    decoy = "]" if level == 0 else ("]]" if level == 1 else "]=]")
    ja = f"妖精与库鲁刚{decoy}妖精"
    fields = [
        ("jt", q, ja),
        ("jq", q, ja),
        ("t", '"', "贝阿托莉丝"),
        ("src", '"', "2026-10-01"),
    ]
    if layout == "multiline":
        text = build.emit_table([{"fields": fields}])
    else:
        parts = [
            f"{n} = {qq}{r}{']' + qq[1:-1] + ']' if qq.startswith('[') else qq}"
            for n, qq, r in fields
        ]
        text = "local p = {}\np.list = { {" + ", ".join(parts) + "} }\nreturn p\n"
        assert build.parse_table(text)

    replay = _build_replay(Counter())
    got, _ = _real_bot_translate(monkeypatch, text, title="Module:NekoQuote/2026-10")
    assert got == replay(text)
    assert build.parse_table(got)
    out_fields = build.parse_table(got)[0][0]
    assert field_value(out_fields, "jt") == ja
    assert field_value(out_fields, "jq") == ja
    jt_quote = next(qq for n, qq, _ in out_fields if n == "jt")
    assert jt_quote == q
    assert field_value(out_fields, "t") == "碧翠丝"
    assert replay(got) == got
    assert pull_wiki.rule_only_tq_replay(text, got)


@pytest.mark.parametrize(
    ("text", "want"),
    [
        (
            'jt = [[妖精]], jq = [==[库鲁刚]==], t = "贝阿托莉丝", q = "库鲁刚"',
            'jt = [[妖精]], jq = [==[库鲁刚]==], t = "碧翠丝", q = "库尔干"',
        ),
        (
            'jt = [=[含 ]] 与 妖精]=], t = "贝阿托莉丝"',
            'jt = [=[含 ]] 与 妖精]=], t = "碧翠丝"',
        ),
        (
            'jt = "库鲁刚", myjt = "库鲁刚", jqx = "库鲁刚", obj.jt = "库鲁刚"',
            'jt = "库鲁刚", myjt = "库尔干", jqx = "库尔干", obj.jt = "库尔干"',
        ),
        (
            'jt = "未闭合, t = "贝阿托莉丝"',
            'jt = "未闭合, t = "碧翠丝"',
        ),
        (
            'jt = [=[\n跨行 妖精 与 库鲁刚\n]=],\njt2 = "库鲁刚"',
            'jt = [=[\n跨行 妖精 与 库鲁刚\n]=],\njt2 = "库尔干"',
        ),
    ],
)
def test_lua_jq_jt_inline_and_boundaries(monkeypatch, text, want):
    from src.tools.audit_translation_log import _build_replay

    replay = _build_replay(Counter())
    got, _ = _real_bot_translate(monkeypatch, text)
    assert got == want
    assert replay(text) == got
    assert replay(got) == got


@pytest.mark.parametrize(
    "src",
    [
        "<nowiki>{{</nowiki>凛果<nowiki>}}</nowiki>",
        "<nowiki>{{</nowiki>\n正文凛果\n<nowiki>}}</nowiki>",
        "<nowiki>{</nowiki>{凛果<nowiki>} }</nowiki>正文凛果",
    ],
)
def test_template_structure_index_masks_nowiki_halves(monkeypatch, src):
    """两段 nowiki 示例各含半个花括号时，中间真实正文凛果不能被当成模板名漏改。"""
    from src.tools.audit_translation_log import _build_replay

    replay = _build_replay(Counter())
    got, _ = _real_bot_translate(monkeypatch, src)
    assert got == replay(src)
    assert replay(got) == got
    assert got == src.replace("凛果", "{{Ringa}}")


def test_structural_index_still_protects_real_templates_and_nowiki_self_example(
    monkeypatch,
):
    from src.tools.audit_translation_log import _build_replay

    replay = _build_replay(Counter())
    src = "<nowiki>{{凛果}}</nowiki> {{凛果}} 凛果 [[凛果|凛果]]"
    got, _ = _real_bot_translate(monkeypatch, src)
    assert got == replay(src)
    assert got == ("<nowiki>{{凛果}}</nowiki> {{凛果}} {{Ringa}} [[凛果|{{Ringa}}]]")
