"""译名注入 glossary 的纯函数测试（不触 LLM）。"""

import sys
from pathlib import Path
from random import Random
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parents[1]))

import translations
from src.nekoquote import llm
from src.nekoquote.llm import glossary_lines


def test_glossary_hit_and_format():
    out = glossary_lines(["ラチンスに伝える際のスバルの躊躇い"])
    assert "ラチンス = 拉珍斯" in out
    assert "必须使用" in out


def test_glossary_echidna_forms_disambiguated():
    """强欲魔女与人工精灵的不同日文原名分别注入各自译名。"""
    out = glossary_lines(["エキドナと襟ドナの会話"])
    assert "\nエキドナ = 艾姬多娜\n" in out
    assert "\n襟ドナ = 围巾多娜\n" in out


def test_glossary_name_segments_injected():
    """全名原文中的姓与名分别注入（ナツキ=菜月、リゲル=雷吉尔）。"""
    out = glossary_lines(["ナツキ·リゲルの誕生日"])
    assert "\nナツキ = 菜月\n" in out
    assert "リゲル = 雷吉尔" in out


def test_glossary_segments_split_on_space_and_middle_dots():
    """日文姓名切分同时认空格（菜月 賢一）与两种中点（·、・）。"""
    space_segs = list(llm._segment_surfaces(SimpleNamespace(ja="菜月 賢一")))
    assert "菜月" in space_segs and "賢一" in space_segs
    for sep in ("·", "・"):
        segs = list(llm._segment_surfaces(SimpleNamespace(ja=f"ナツキ{sep}スバル")))
        assert segs == ["ナツキ", "スバル"]
    g = llm._build_glossary()
    assert g["菜月 賢一"] == "菜月贤一"


def test_glossary_no_hit():
    assert glossary_lines(["今日は良い天気ですね"]) == ""


def test_compound_spells_do_not_claim_individual_words():
    glossary = llm._build_glossary()
    assert glossary["レンタル・ゴーア"] == "租借的·戈亚"
    assert glossary["ゴーア"] == "戈亚"
    assert glossary["ディメンジョン・ゲート"] == "Dimension gate"
    assert glossary["ヘルズ・スナイプ"] == "Hell's snipe"
    for word in ("レンタル", "ゲート", "シザース", "くりえいと", "スナイプ"):
        assert word not in glossary


def test_compound_spells_mask_only_their_own_span():
    spells = "ジーザス・シザース・ヘルファイアフォームとレンタル・ゴーア"
    out = glossary_lines([spells])
    assert "ジーザス・シザース・ヘルファイアフォーム = 圣人巨钳地狱火形态" in out
    assert "レンタル・ゴーア = 租借的·戈亚" in out
    assert "\nイア = " not in out and "\nゴーア = " not in out
    mixed = glossary_lines([spells + "とゴーア", "イア"])
    assert "\nイア = 依亚\n" in mixed and "\nゴーア = 戈亚\n" in mixed


def test_glossary_order_independent(monkeypatch):
    """任意条目排列都生成完全相同的注入词典（含迭代顺序）。"""
    expected = list(llm._build_glossary().items())
    entries = list(translations.ENTRIES)
    shuffled = entries.copy()
    Random(0).shuffle(shuffled)
    for permuted in [
        list(reversed(entries)),
        sorted(entries, key=lambda e: e.std),
        shuffled,
    ]:
        monkeypatch.setattr(translations, "ENTRIES", permuted)
        assert list(llm._build_glossary().items()) == expected
