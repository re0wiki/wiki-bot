"""F02/F08 离线回归：分类注释边界与空正文拒绝、内链标题身份一致性。"""

import json

import pytest
import wikitextparser as wtp
from test_llm_publish import META, SLUG, FakeWiki, lt, make_work


def _category_lines(text):
    return [
        link.string
        for link in wtp.parse(text).wikilinks
        if link.target.split(":", 1)[0].strip().casefold()
        in {"category", "分类", "分類"}
    ]


def _prepare_work(tmp_path, monkeypatch, old, body, info_api=None):
    work = tmp_path / "work"
    monkeypatch.setattr(lt, "WORK", work)
    monkeypatch.setattr(lt, "noun_clues", lambda *a: [])
    monkeypatch.setattr(lt, "known_nouns", lambda *a: [])

    def default_api(base, **kw):
        assert kw["prop"] == "info"
        titles = kw["titles"].split("|")
        norm = [{"from": t, "to": t.replace("_", " ")} for t in titles if "_" in t]
        pages = [{"title": t.replace("_", " "), "missing": True} for t in titles]
        return {"query": {"pages": pages, "normalized": norm}}

    monkeypatch.setattr(lt, "api", info_api or default_api)
    lt.write_work_files(
        (META["cold"], META["title"], old, 90, META["en_title"], 100, body)
    )
    conv = (work / f"{SLUG}.conv.txt").read_text(encoding="utf-8")
    meta = json.loads((work / f"{SLUG}.meta.json").read_text(encoding="utf-8"))
    return work, conv, meta


def _install_live(wiki, live, revid=91):
    wiki.content = live
    wiki.parentid = wiki.revid
    wiki.revid = revid
    wiki.comment = "LLM: revid 100（模型：test；更新）"


# ------------------------------------------------------------ F02 分类内部注释与空正文


@pytest.mark.parametrize(
    "cat_line",
    [
        "[[Category:保留类|甲<!--说明-->]]",
        "[[Category:保留类|<!--编者注-->甲]]",
        "[[分類:保留类|乙<!--注-->]]",
    ],
)
def test_category_inner_comment_line_preserved_on_publish_and_republish(
    tmp_path, monkeypatch, cat_line
):
    old = f"{{{{Init}}}}\n旧文完整正文。\n{cat_line}\n[[en:Test]]\n"
    work, _, _ = _prepare_work(tmp_path, monkeypatch, old, "English body text.")

    _, cats = lt.split_categories(old)
    assert [line for _, line in cats] == [cat_line]

    wiki = FakeWiki(
        monkeypatch, content=old, revid=90, strict_base=True, trim_newline=True
    )
    draft_file = work / f"{SLUG}.new.txt"
    draft_file.write_text("{{Init}}\n\n新正文。\n[[en:Test]]\n", encoding="utf-8")
    lt.cmd_publish(SLUG)
    assert cat_line in _category_lines(wiki.content)
    assert wiki.content.count("机翻待校对") == 1

    draft_file.write_text("{{Init}}\n\n修正正文。\n[[en:Test]]\n", encoding="utf-8")
    lt.cmd_republish(SLUG)
    lt.cmd_done(SLUG)
    assert cat_line in _category_lines(wiki.content)
    assert wiki.content.count("机翻待校对") == 1
    assert len(wiki.saved) == 2 and not (work / f"{SLUG}.meta.json").exists()


def test_proofread_category_with_inner_comment_kept_once(tmp_path, monkeypatch):
    old_cat = "[[Category:机翻待校对|旧<!--注-->]]"
    old = f"{{{{Init}}}}\n旧文完整正文。\n{old_cat}\n[[en:Test]]\n"
    work, _, _ = _prepare_work(tmp_path, monkeypatch, old, "English body text.")
    wiki = FakeWiki(
        monkeypatch, content=old, revid=90, strict_base=True, trim_newline=True
    )
    (work / f"{SLUG}.new.txt").write_text(
        "{{Init}}\n\n新正文。\n[[Category:机翻待校对|A<!--注-->]]\n[[en:Test]]\n",
        encoding="utf-8",
    )
    lt.cmd_publish(SLUG)
    lt.cmd_done(SLUG)
    proof_lines = [
        line
        for line in _category_lines(wiki.content)
        if line.startswith("[[Category:机翻待校对")
    ]
    assert proof_lines == [old_cat]


@pytest.mark.parametrize(
    "blank_body",
    [
        "[[Category:机翻待校对|A<!--注-->]]",
        "[[Cat<!--注-->egory:机翻待校对]]",
        "[[Category:机翻待校对|<!--注-->甲]]",
        "<!--[[Category:机翻待校对]]-->",
        "<nowiki>[[Category:机翻待校对]]</nowiki>",
    ],
)
def test_proof_only_or_disabled_category_draft_rejected_everywhere(
    tmp_path, monkeypatch, blank_body
):
    old = "{{Init}}\n\n旧文有完整正文。\n[[en:Test]]\n"
    draft = f"{{{{Init}}}}\n{blank_body}\n[[en:Test]]\n"
    assert not lt.has_meaningful_body(draft)

    # 首发保存前拒绝
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text("新正文。", encoding="utf-8")
    new_file = work / f"{SLUG}.new.txt"
    new_file.write_text(draft, encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    with pytest.raises(SystemExit, match="空白成稿"):
        lt.cmd_publish(SLUG)
    assert wiki.saved == [] and (work / f"{SLUG}.meta.json").exists()

    # 首发成功后的修正（republish）保存前同样拒绝
    new_file.write_text("{{Init}}\n\n合法正文。\n[[en:Test]]\n", encoding="utf-8")
    lt.cmd_publish(SLUG)
    new_file.write_text(draft, encoding="utf-8")
    with pytest.raises(SystemExit, match="空白成稿"):
        lt.cmd_republish(SLUG)
    assert len(wiki.saved) == 1

    # done 独立回读线上坏稿（含重复机翻待校对来源）也拒绝并保留 WIP
    live = (
        f"{{{{Init}}}}\n{blank_body}\n[[Category:机翻待校对]]\n"
        "<!-- LLM: revid 100; 2026-01-01T00:00:00+00:00 -->\n\n[[en:Test]]"
    )
    meta = json.loads((work / f"{SLUG}.meta.json").read_text(encoding="utf-8"))
    meta.pop("published", None)
    lt.save_json(work / f"{SLUG}.meta.json", meta)
    _install_live(wiki, live)
    with pytest.raises(SystemExit):
        lt.cmd_done(SLUG)
    assert (work / f"{SLUG}.meta.json").exists()


def test_done_rejects_duplicate_proofread_categories_left_online(tmp_path, monkeypatch):
    old = "{{Init}}\n\n旧文完整正文。\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    live = (
        "{{Init}}\n新正文。\n[[Category:机翻待校对|A]]\n"
        "[[Category:机翻待校对]]\n<!-- LLM: revid 100; 2026-01-01 -->\n\n[[en:Test]]"
    )
    wiki = FakeWiki(monkeypatch, content=old, revid=90)
    _install_live(wiki, live)
    with pytest.raises(SystemExit, match="分类"):
        lt.cmd_done(SLUG)
    assert (work / f"{SLUG}.meta.json").exists()


# ------------------------------------------------------------ F08 内链标题身份


@pytest.mark.parametrize(
    ("raw", "conv_piece"),
    [
        ("[[Meteor|meteor]]", "[[meteor]]"),
        ("[[Test_Page|Caption]]", "[[Test Page|Caption]]"),
        ("[[File:OK.jpg|thumb|[[Meteor|meteor]]]]", "[[meteor]]"),
        ("[[File:OK.jpg|thumb|[[Test_Page|Caption]]]]", "[[Test Page|Caption]]"),
    ],
)
def test_unresolved_cosmetic_link_identity_publish_republish_done(
    tmp_path, monkeypatch, raw, conv_piece
):
    old = "{{Init}}\n\n旧正文。\n[[en:Test]]\n"
    body = "A sentence with an actual internal link. " + raw
    work, conv, _ = _prepare_work(tmp_path, monkeypatch, old, body)
    assert conv_piece in conv
    wiki = FakeWiki(
        monkeypatch, content=old, revid=90, strict_base=True, trim_newline=True
    )
    draft_file = work / f"{SLUG}.new.txt"
    draft_file.write_text(
        "{{Init}}\n\n"
        + conv.replace("A sentence with an actual internal link.", "新正文。")
        + "\n[[en:Test]]\n",
        encoding="utf-8",
    )
    lt.cmd_publish(SLUG)
    assert conv_piece in wiki.content
    lt.cmd_done(SLUG)
    assert not (work / f"{SLUG}.meta.json").exists()


def test_unresolved_link_original_or_first_upper_spelling_allowed(
    tmp_path, monkeypatch
):
    old = "{{Init}}\n\n旧正文。\n[[en:Test]]\n"
    body = "A sentence with an actual internal link. [[Meteor|meteor]]"
    work, _, _ = _prepare_work(tmp_path, monkeypatch, old, body)
    wiki = FakeWiki(
        monkeypatch, content=old, revid=90, strict_base=True, trim_newline=True
    )
    draft_file = work / f"{SLUG}.new.txt"
    draft_file.write_text(
        "{{Init}}\n\n新正文。[[Meteor]]\n[[en:Test]]\n", encoding="utf-8"
    )
    lt.cmd_publish(SLUG)
    lt.cmd_done(SLUG)
    assert "[[Meteor]]" in wiki.content


def test_mapped_underscore_link_redirects_converted_to_final_target(
    tmp_path, monkeypatch
):
    def redirect_api(base, **kw):
        assert kw["prop"] == "info"
        titles = kw["titles"].split("|")
        norm = [{"from": t, "to": t.replace("_", " ")} for t in titles if "_" in t]
        reds = [{"from": t.replace("_", " "), "to": "角色:目标"} for t in titles]
        return {
            "query": {
                "pages": [{"title": "角色:目标"}],
                "normalized": norm,
                "redirects": reds,
            }
        }

    old = "{{Init}}\n\n旧正文。\n[[en:Test]]\n"
    body = "A sentence with an actual internal link. [[Test_Page|Caption]]"
    work, conv, meta = _prepare_work(
        tmp_path, monkeypatch, old, body, info_api=redirect_api
    )
    assert meta["link_map"].get("Test_Page") == "角色:目标"
    assert "[[角色:目标|Caption]]" in conv

    wiki = FakeWiki(
        monkeypatch, content=old, revid=90, strict_base=True, trim_newline=True
    )
    (work / f"{SLUG}.new.txt").write_text(
        "{{Init}}\n\n"
        + conv.replace("A sentence with an actual internal link.", "新正文。")
        + "\n[[en:Test]]\n",
        encoding="utf-8",
    )
    lt.cmd_publish(SLUG)
    lt.cmd_done(SLUG)
    assert "[[角色:目标|Caption]]" in wiki.content


@pytest.mark.parametrize(
    ("unresolved", "bad_link"),
    [
        (["Meteor"], "[[METEOR]]"),
        (["Re:Zero"], "[[Re:zero]]"),
        (["Re:Zero"], "[[RE:Zero]]"),
        (["角色:Alice"], "[[角色:alice]]"),
        (["Test_Page"], "[[Test page]]"),
        (["Meteor#Part"], "[[Meteor#Other]]"),
        (["Meteor"], "[[角色:Meteor]]"),
        (["Meteor"], "[[骨架未准入目标]]"),
    ],
)
def test_link_identity_rejects_changed_case_anchor_namespace_and_unknown(
    tmp_path, monkeypatch, unresolved, bad_link
):
    old = "{{Init}}\n\n旧正文。\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    meta = dict(META, unresolved_links=unresolved)
    lt.save_json(work / f"{SLUG}.meta.json", meta)
    draft = f"{{{{Init}}}}\n\n新正文。{bad_link}\n[[en:Test]]\n"
    new_file = work / f"{SLUG}.new.txt"
    new_file.write_text(draft, encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    with pytest.raises(SystemExit, match="内链"):
        lt.cmd_publish(SLUG)
    assert wiki.saved == [] and (work / f"{SLUG}.meta.json").exists()

    live = (
        f"{{{{Init}}}}\n新正文。{bad_link}\n[[Category:机翻待校对]]\n"
        "<!-- LLM: revid 100; 2026-01-01 -->\n\n[[en:Test]]"
    )
    _install_live(wiki, live)
    with pytest.raises(SystemExit, match="内链"):
        lt.cmd_done(SLUG)
    assert (work / f"{SLUG}.meta.json").exists()


def test_skeleton_only_raw_target_not_added_to_whitelist(tmp_path, monkeypatch):
    old = "{{Init}}\n\n旧正文。\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text(
        "骨架含 [[骨架里未映射的链接]]。", encoding="utf-8"
    )
    draft = "{{Init}}\n\n正文含 [[骨架里未映射的链接]]。\n[[en:Test]]\n"
    (work / f"{SLUG}.new.txt").write_text(draft, encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    with pytest.raises(SystemExit, match="内链"):
        lt.cmd_publish(SLUG)
    assert wiki.saved == []
