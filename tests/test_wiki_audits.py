"""双向声明、样式引用和标题统计的离线反例。"""

from unittest.mock import Mock

import pytest

from src.tools import audit_langlinks as audit
from src.tools import check_css_imports as css
from src.tools import scan_title_prefixes as prefix


def test_langlinks_distinguish_cross_link_and_unknown_targets():
    en = {
        "E1": "",
        "E2": "",
        "Not transferred": "",
        "Old": "#REDIRECT [[Mid]]",
        "Mid": "#REDIRECT [[E1#x]]",
        "Cycle": "#REDIRECT [[Cycle]]",
    }
    zh = {
        "E1": "#重定向 [[一]]",
        "一": "[[en:E2]]",
        "E2": "#REDIRECT [[中]]",
        "中": "#REDIRECT [[二]]",
        "二": "<!-- [[en:X]] -->[[EN:e2#test|label]]",
        "三": "[[en:Old]]",
        "四": "[[en:Not__transferred]]",
        "五": "[[en:Cycle]]",
        "六": "[[en:Absent]]",
        "七": "<nowiki>[[en:Old]]</nowiki>",
    }
    result = audit.compare(en, zh)
    assert result["match"] == [("E2", "二")]
    assert result["cross_link"] == [("一", "E2", "二")]
    assert result["divergent"] == [("E1", "一", "E2")]
    assert result["duplicate_claim"] == [("E2", ["一", "二"])]
    assert result["link_no_counterpart"] == [("四", "Not transferred", None)]
    assert result["link_via_en_redirect"] == [("三", "Old", "E1")]
    assert result["dead_link"] == [("六", "Absent")]
    assert result["unresolved_redirect"] == [("en", "五", "Cycle")]


def test_css_import_scope():
    common = """/* @import "MediaWiki:Comment.css"; */
    @import url("/zh/wiki/MediaWiki:One.css?action=raw");
    @import "MediaWiki:Two.css";
    @import url(/zh/index.php?title=MediaWiki%3AThree.css&action=raw);
    @import "u:dev:MediaWiki:Foreign.css";
    @import "https://elsewhere.invalid/zh/wiki/MediaWiki:Remote.css";
    a {content:"MediaWiki:Unrelated.css"}
    """
    assert list(css.local_imports(common)) == [
        "MediaWiki:One.css",
        "MediaWiki:Two.css",
        "MediaWiki:Three.css",
    ]


def test_prefix_scan_separates_retired_redirects_and_checks_both_sources(
    monkeypatch, capsys
):
    site = Mock()
    site.allpages.side_effect = [
        [Mock(title=lambda: "角色:甲")],
        [Mock(title=lambda: "退役:乙")],
    ]
    monkeypatch.setattr(prefix, "PSEUDO_PREFIXES", ["角色", "漫画"])
    monkeypatch.setattr(prefix.pywikibot, "Site", Mock(return_value=site))
    monkeypatch.setattr(
        prefix.pywikibot,
        "Page",
        Mock(
            side_effect=[
                Mock(text="local prefixes = {'漫画'}"),
                Mock(text="[[:分类:角色]]"),
            ]
        ),
    )
    monkeypatch.setattr("sys.argv", ["scan_title_prefixes.py"])
    with pytest.raises(SystemExit) as exc:
        prefix.main()
    assert exc.value.code == 1
    assert [c.kwargs["filterredir"] for c in site.allpages.call_args_list] == [
        False,
        True,
    ]
    out = capsys.readouterr().out
    assert "退役:乙" not in out and "['角色']" in out and "['漫画']" in out
