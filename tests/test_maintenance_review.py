"""按审核通过的修订整理新搬运页，分类软重定向只补缺页。"""

from unittest.mock import Mock

import pytest

from src.tools import maintenance_review as review

SRC = "{{Init}}\n{{To do}}\n正文\n[[en:X]]\n\n[[Category:角色]]\n[[Category:新搬运待整理]]"


def page(text=SRC, rev=123, title="角色:X", ns=0):
    return {
        "title": title,
        "ns": ns,
        "revisions": [{"revid": rev, "slots": {"main": {"content": text}}}],
    }


def test_finish_only_approved_active_line():
    changes = review.finish_plan({"角色:X": page()}, [123])
    assert changes == {"角色:X": (123, SRC.rsplit("\n", 1)[0])}
    assert not review.finish_plan({}, [])
    with pytest.raises(ValueError, match="修订"):
        review.finish_plan({"角色:X": page()}, [122, 123])


def test_anchors_only_apply_live_matches_to_approved_revisions(monkeypatch):
    src = SRC.replace("正文", "[[其他#Who|人]] [[其他#Unknown|?]]")
    items = {"角色:X": page(src), "角色:Y": page(SRC, 124, "角色:Y")}
    inspect = Mock(
        return_value={"角色:X": {"其他#Who": "其他#谁", "其他#Unknown": None}}
    )
    monkeypatch.setattr(review, "inspect_links", inspect)
    assert review.anchor_plan(None, items, [123]) == {
        "角色:X": (123, src.replace("#Who", "#谁"))
    }
    inspect.assert_called_once_with(None, {"角色:X": items["角色:X"]})
    with pytest.raises(ValueError, match="修订"):
        review.anchor_plan(None, items, [125])


@pytest.mark.parametrize(
    "text",
    [
        SRC + "\n[[Category:新搬运待整理]]",
        SRC + "\n[[分类:新搬运待整理|X]]",
        SRC + "\n另见[[Category:新搬运待整理|Y]]",
        SRC + "\n[[en:Y]]",
        SRC.replace("[[en:X]]", "{{T|\n[[en:X]]\n}}"),
        SRC.replace("[[en:X]]", "<!--[[en:X]]-->"),
        SRC.replace("[[Category:新搬运待整理]]", "{{T|\n[[Category:新搬运待整理]]\n}}"),
        SRC.replace(
            "[[Category:新搬运待整理]]",
            "<nowiki>\n[[Category:新搬运待整理]]\n</nowiki>",
        ),
        SRC.replace(
            "[[Category:新搬运待整理]]",
            "<!--as-is-->\n[[Category:新搬运待整理]]\n<!--/as-is-->",
        ),
        SRC.replace("[[Category:新搬运待整理]]", "[[Category:新搬运待整理|X]]"),
        SRC.replace("{{Init}}", "#REDIRECT [[B]]"),
    ],
)
def test_finish_rejects_ambiguous_or_disabled_markers(text):
    with pytest.raises(ValueError):
        review.finish_plan({"角色:X": page(text)}, [123])


def test_redirects_only_for_missing_unambiguous_counterpart():
    cats = {
        "模板": "[[en:Category:Templates]]",
        "Elf": "[[en:Category:Elf]]",
        "中文": "[[en:Category:Exists]]",
        "Exists": "不覆盖",
        "甲": "[[en:Category:Conflict]]",
        "乙": "[[en:Category:Conflict]]",
        "丙": "[[en:Category:Oops#Section]]",
        "丁": "{{T|\n[[en:Category:Nested]]\n}}",
    }
    assert review.redirect_plan(cats) == {
        "Category:Templates": (None, "{{Category redirect|模板}}")
    }


@pytest.mark.parametrize("apply", [True, False])
@pytest.mark.parametrize("create", [True, False])
def test_execute_preflight_and_readback(monkeypatch, apply, create):
    site = Mock()
    check = Mock()
    monkeypatch.setattr(review, "check_zh_site", check)
    title = "Category:Templates" if create else "角色:X"
    ns = 14 if create else 0
    before = {"missing": True, "title": title, "ns": ns} if create else page()
    old = None if create else 123
    after = page("成稿", 124, title, ns)
    after["revisions"][0]["parentid"] = old or 0
    read = Mock(side_effect=[{title: before}, {title: after}])
    monkeypatch.setattr(review, "read_pages", read)
    target = Mock(site=site, title=lambda: title, namespace=lambda: ns)
    monkeypatch.setattr(review.pwb, "Page", Mock(return_value=target))
    review.execute(site, {title: (old, "成稿")}, apply=apply)
    if apply:
        check.assert_called_with(site)
        assert read.call_count == 2 and target.text == "成稿"
        opts = target.save.call_args.kwargs
        assert opts["bot"] and not opts["apply_cosmetic_changes"]
        if create:
            assert opts["createonly"]
        else:
            assert opts["nocreate"] and opts["baserevid"] == 123
    else:
        target.save.assert_not_called()


def test_execute_blocks_changed_revision_and_abnormal_parent(monkeypatch):
    site = Mock()
    monkeypatch.setattr(review, "check_zh_site", Mock())
    target = Mock(site=site, title=lambda: "角色:X", namespace=lambda: 0)
    monkeypatch.setattr(review.pwb, "Page", Mock(return_value=target))
    changed = page("新修订", 125)
    changed["revisions"][0]["parentid"] = 124
    read = Mock(
        side_effect=[{"角色:X": changed}, {"角色:X": page()}, {"角色:X": changed}]
    )
    monkeypatch.setattr(review, "read_pages", read)
    with pytest.raises(RuntimeError, match="基线"):
        review.execute(site, {"角色:X": (123, "新修订")}, apply=True)
    target.save.assert_not_called()
    with pytest.raises(RuntimeError, match="回读"):
        review.execute(site, {"角色:X": (123, "新修订")}, apply=True)
