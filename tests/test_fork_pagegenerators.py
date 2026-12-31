"""用真实 GeneratorFactory 离线核对命名空间、合并顺序和总量。"""

from unittest.mock import MagicMock, Mock

import pytest

import pywikibot as pwb
from pywikibot.data import api
from pywikibot.pagegenerators import GeneratorFactory, GoogleSearchPageGenerator
from pywikibot.site import BaseSite


class Wiki(BaseSite):
    maxlimit = 50

    def namespace(self, ns):
        return self.namespaces[ns].canonical_name


@pytest.fixture
def site():
    return Wiki("zh", "re0")


def titles(site, *args, gen=None, preload=False):
    factory = GeneratorFactory(site)
    assert factory.handle_args(args) == []
    pages = factory.getCombinedGenerator(gen, preload=preload)
    assert pages is not None
    return [page.title() for page in pages]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("-page:A", "-page:B", "-ns:10"), []),
        (("-page:A", "-page:B", "-ns:10", "-limit:1"), []),
        (("-page:A", "-page:B", "-limit:1"), ["A"]),
        (("-limit:1", "-page:A", "-page:Template:B", "-ns:10"), ["Template:B"]),
        (("-page:A", "-page:B", "-limit:1", "-titleregex:B"), []),
        (("-page:A", "-limit:0"), []),
    ],
)
def test_page_scope(site, args, expected):
    assert titles(site, *args) == expected


def test_local_namespace_filter_precedes_limit(site):
    pages = (pwb.Page(site, t) for t in ["A", "Template:B", "Template:C"])
    assert titles(site, "-ns:10", "-limit:1", gen=pages) == ["Template:B"]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ((), "ABCDXE"),
        (("-limit:4",), "AXBC"),
        (("-intersect", "-limit:1"), "A"),
    ],
)
def test_combine_before_limit_and_preload(site, tmp_path, args, expected):
    path = tmp_path / "pages.txt"
    path.write_text("X\nA\nC\nE\n", encoding="utf-8")
    pages = (pwb.Page(site, t) for t in "ABCD")
    site.preloadpages = Mock(side_effect=lambda group, **kw: group)
    result = titles(site, f"-file:{path}", *args, gen=pages, preload=True)
    assert result == list(expected)
    assert [p.title() for p in site.preloadpages.call_args.args[0]] == result


def test_limit_stops_mid_round(site):
    source = iter([pwb.Page(site, "A"), pwb.Page(site, "B")])
    site.allpages = Mock(return_value=source)
    assert titles(site, "-page:First", "-start:!", "-limit:1") == ["First"]
    assert next(source).title() == "A"


def test_extra_generator_preserves_start_range(site):
    site.allpages = Mock(return_value=(pwb.Page(site, t) for t in "BC"))
    pages = [pwb.Page(site, "A")]
    assert titles(site, "-start:B", "-until:C", "-limit:2", gen=pages) == ["A", "B"]
    site.allpages.assert_called_once_with(
        start="B", until="C", namespace=0, filterredir=False
    )


@pytest.mark.parametrize("first", ["-page:A", "-start:A"])
def test_start_keeps_its_turn_between_sources(site, first):
    site.allpages = Mock(side_effect=lambda start, **kw: [pwb.Page(site, start)])
    assert titles(site, first, "-start:B", "-page:C", "-limit:2") == ["A", "B"]


def test_cleared_sources_do_not_reintroduce_start(site):
    # interwiki -restore 清空原来源后传入断点生成器，保留过滤条件。
    site.allpages = Mock(return_value=[pwb.Page(site, "Other")])
    factory = GeneratorFactory(site)
    assert factory.handle_args(["-start:!", "-ns:0", "-limit:2"]) == []
    factory.gens.clear()
    pages = [pwb.Page(site, t) for t in ("Template:A", "B")]
    combined = factory.getCombinedGenerator(pages)
    assert combined is not None
    assert list(combined) == [pages[1]]
    site.allpages.assert_not_called()


@pytest.mark.parametrize("args", [(), ("-limit:2",)])
def test_category_does_not_consume_shared_namespaces(site, args):
    site.categorymembers = Mock(return_value=[])
    assert titles(site, "-cat:X", "-cat:Y", "-page:A", "-ns:10", *args) == []
    assert [c.kwargs["namespaces"] for c in site.categorymembers.call_args_list] == [
        {10},
        {10},
    ]


def page_query(site, module, prefix, *, native_ns):
    site.mw_version = "1.41"
    site.logged_in = Mock(return_value=False)
    site._request_class = Mock(return_value=api.Request)
    site._paraminfo = MagicMock()
    site._paraminfo.__getitem__.return_value = {"prefix": prefix}
    params = {
        "limit": {"max": 50},
        "namespace": {"type": "namespace"} if native_ns else None,
    }
    site._paraminfo.parameter.side_effect = lambda module, name: params.get(name)
    return api.PageGenerator(module, site=site)


@pytest.mark.parametrize(("total", "limit"), [(1, 2), (None, 1)])
def test_query_respects_both_source_and_factory_limits(site, total, limit):
    gen = page_query(site, "allpages", "ap", native_ns=True)
    gen.set_maximum_items(total)
    data = [{"pageid": i, "ns": 10, "title": f"Template:{i}"} for i in (1, 2)]
    gen.request.submit = Mock(return_value={"query": {"pages": data}})
    assert titles(site, "-ns:10", f"-limit:{limit}", gen=gen) == ["Template:1"]
    assert gen.request["gapnamespace"] == [10]
    assert gen.request["gaplimit"] == ["1"]


def test_query_without_namespace_parameter_can_continue(site):
    gen = page_query(site, "querypage", "qp", native_ns=False)
    first = {"pageid": 1, "ns": 0, "title": "A"}
    second = {"pageid": 2, "ns": 10, "title": "Template:B"}
    gen.request.submit = Mock(
        side_effect=[
            {"query": {"pages": [first]}, "continue": {"gqpoffset": 1}},
            {"query": {"pages": [second]}},
        ]
    )
    assert titles(site, "-ns:10", "-limit:1", gen=gen) == ["Template:B"]


def test_google_preserves_explicit_source_total(site, monkeypatch):
    site.articlepath = "/zh/wiki/{}"
    monkeypatch.setattr(pwb, "Site", lambda: site)

    def search(query, *, num_results, unique):
        for i in range(num_results):
            yield f"https://{site.hostname()}/zh/wiki/T{i}"

    monkeypatch.setattr(GoogleSearchPageGenerator, "queryGoogle", staticmethod(search))
    assert titles(site, "-google:test", "-limit:11") == [f"T{i}" for i in range(11)]
    gen = GoogleSearchPageGenerator("test", site=site, total=1)
    assert titles(site, "-limit:2", gen=gen) == ["T0"]
