"""搬运页的渲染链接、章节对照与跨语言冲突溯源。"""

from unittest.mock import Mock

import pytest

from src.tools import maintenance_links as ml


def test_rendered_destinations():
    html = (
        '<a href="/zh/wiki/角色:A%20B#A_B">X</a>'
        '<a href="/zh/wiki/角色:A_B#%E5%90%8D">名</a>'
        '<a href="https://other/zh/wiki/X#Z">外站</a>'
        '<a href="/wiki/X#Z">en</a><a href="#cite_1">脚注</a>'
        '<a href="/zh/wiki/T?variant=zh-hant#Z">变体</a>'
        '<a href="/zh/wiki/T">全文</a>'
    )
    assert ml.fragments(html) == {("角色:A B", "名"), ("角色:A B", "A B")}


def test_unique_section_pair_needs_exact_heading_lead_and_live_anchor():
    body = "=== 人名 ===\n{{R|人名|Name|仮名}}介绍。\n"
    assert ml.section_pairs(body, {"人名"}) == {"Name": "人名"}
    assert not ml.section_pairs(body, set())
    assert not ml.section_pairs(body + body, {"人名", "人名 2"})
    assert not ml.section_pairs(body + "=== 人名 ===\n其他", {"人名", "人名 2"})
    assert not ml.section_pairs(body + "===人名===\n其他", {"人名", "人名 2"})
    assert not ml.section_pairs(body, {"人名", "人名 2"})
    assert not ml.section_pairs(body + body.replace("人名", "乙"), {"人名", "乙"})
    assert not ml.section_pairs(body.replace("R|人名", "R|甲"), {"人名"})
    assert not ml.section_pairs("<nowiki>\n" + body + "</nowiki>", {"人名"})


def test_fix_only_reviewed_piped_targets():
    src = "[[页#Old|A]] [[页#Old]] <!--[[页#Old|B]]--> [[:en:页#Old|E]]"
    src += "<!--as-is-->[[页#Old|C]]<!--/as-is-->"
    changed = ml.repair_fragments(src, {"页#Old": "页#新"})
    assert changed == src.replace("#Old|A", "#新|A")
    assert ml.repair_fragments(changed, {"页#Old": "页#新"}) == changed


def test_parse_must_match_source_revision():
    site = Mock()
    site.simple_request.return_value.submit.return_value = {"parse": {"revid": 8}}
    with pytest.raises(RuntimeError, match="修订"):
        ml.render(site, {"title": "T", "revisions": [{"revid": 7}]})


def test_conflict_sources_and_edges_ignore_comments_and_inline_links():
    report = "* [[:正文]]：fr 有多个候选，已中止同步：[[:fr:Felt]]、[[:fr:felt]]"
    assert ml.conflicts(report) == {"正文": [("fr", ["Felt", "felt"])]}
    src = "[[en:X#Heading]]\n[[:fr:Y]]<!--[[en:Z]]-->[[fr:Nom]]\n[[other:X]]"
    assert ml.declarations(src, {"en", "fr"}) == [("en", "X#Heading"), ("fr", "Nom")]


def test_trace_checks_direct_targets_and_backlinks_via_en(monkeypatch, capsys):
    site = Mock(code="zh")
    site.family.langs = {"zh", "en", "fr"}
    report = ml.reports.render(
        "interwiki",
        [
            ("interwiki", "正文", "en", "X", "x"),
            ("interwiki", "正文", "zh", "正文", "重复"),
        ],
    )
    texts = {
        ("zh", ml.reports.ROOT + "interwiki"): (1, report),
        ("zh", "正文"): (2, "[[en:X]]"),
        ("zh", "重复"): (3, "[[en:X]]"),
        ("en", "X"): (4, "[[fr:Autre]]"),
        ("en", "x"): (4, "[[fr:Autre]]"),
        ("fr", "Autre"): (5, "[[en:x]][[zh:重复]]"),
    }

    def read(s, names, **kwargs):
        result = {}
        for name in names:
            pid, text = texts[s.code, name]
            rev = {"revid": 10, "slots": {"main": {"content": text}}}
            result[name] = {"title": name, "pageid": pid, "revisions": [rev]}
        return result

    monkeypatch.setattr(ml, "read_pages", read)
    monkeypatch.setattr(ml.pwb, "Site", lambda code, family: Mock(code=code))
    ml.inspect_interwiki(site)
    output = capsys.readouterr().out
    assert "fr:Autre → en:x" in output and "fr:Autre → zh:重复" in output
    assert output.count("候选在同一页面") == 1
