"""读取层的计数、分页边界与禁用区，不访问站点。"""

from unittest.mock import Mock

import pytest

from src.wiki_read import fetch_categories, query_pages, read_namespace
from src.wiki_text import active_text, en_title, normalize


def site_with(*responses):
    site = Mock()
    site.simple_request.return_value.submit.side_effect = responses
    return site


def test_property_continuation_preserves_all_titles():
    titles = [f"Page{i}" for i in range(50)]
    cats = [{"title": f"Category:X{i}"} for i in range(10)]
    pages = [
        {"pageid": i, "title": t, "categories": cats} for i, t in enumerate(titles, 1)
    ]
    last = {"title": "Page49", "pageid": 50, "categories": [{"title": "Category:Zed"}]}
    cursor = {"clcontinue": "50|Zed", "continue": "||"}
    site = site_with(
        {"query": {"pages": pages}, "continue": cursor}, {"query": {"pages": [last]}}
    )
    result = fetch_categories(site, titles)
    assert list(result) == titles
    assert sum(len(c or []) for c in result.values()) == 501
    assert "Zed" in (result["Page49"] or [])
    assert cursor.items() <= site.simple_request.call_args.kwargs.items()


def test_no_duplicate_titles_or_batches_over_anonymous_limit():
    titles = [f"A{i}" for i in range(51)]
    site = site_with(
        *(
            {"query": {"pages": [{"title": t} for t in group]}}
            for group in (titles[:50], titles[50:])
        )
    )
    assert list(query_pages(site, [*titles, titles[0]])) == titles
    assert [
        c.kwargs["titles"].count("|") + 1 for c in site.simple_request.call_args_list
    ] == [50, 1]


@pytest.mark.parametrize(
    "page",
    [
        None,
        {"missing": True},
        {"invalid": True},
        {},
        {"revisions": []},
        {"revisions": [{"revid": 1, "slots": {"main": {}}}]},
    ],
)
def test_incomplete_namespace_aborts(page):
    site = site_with(
        {"query": {"pages": [] if page is None else [{"title": "A", **page}]}}
    )
    site.allpages.return_value = [Mock(title=lambda: "A")]
    with pytest.raises(ValueError):
        read_namespace(site, 0)


def test_repeated_cursor_or_mutated_page_is_not_a_snapshot():
    data = {
        "query": {"pages": [{"title": "A", "pageid": 1}]},
        "continue": {"clcontinue": "cursor"},
    }
    for last in (data, {"query": {"pages": [{"title": "A", "pageid": 2}]}}):
        with pytest.raises(ValueError):
            fetch_categories(site_with(data, last), ["A"])


@pytest.mark.parametrize("tag", ["nowiki", "pre", "source", "syntaxhighlight", "math"])
def test_mask_is_offset_preserving(tag):
    text = f'<!-- [[en:Old]] -->\n<{tag} lang="x">\n[[en:A]]\n</{tag}>\n[[:en:B]] [[en:c_d#X|label]]'
    masked = active_text(text)
    assert len(text) == len(masked)
    assert masked.index("[[en:c") == text.index("[[en:c")
    assert normalize(en_title(text) or "") == "C d"
    assert en_title("<nowiki/>[[en:Normal]]") == "Normal"
    assert en_title("<!-- [[en:Hidden]]") is None
