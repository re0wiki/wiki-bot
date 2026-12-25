"""src/scripts/re0_redirect.py 的测试（不触碰 wiki）。"""

from types import SimpleNamespace
from typing import Any, cast

from repo_loader import load_module

rd = load_module("re0_redirect", "src/scripts/re0_redirect.py")


# region collect_stems
def test_collect_basic():
    assert rd.collect_stems(["角色:菜月·昴"]) == {"菜月·昴": "角色:菜月·昴"}


def test_collect_skips_no_colon():
    assert rd.collect_stems(["菜月·昴"]) == {}


def test_collect_first_wins():
    """同词干多前缀页保留排序最前者。"""
    titles = ["角色:X", "术语:X"]
    assert rd.collect_stems(titles) == {"X": "角色:X"}


def test_collect_splits_at_first_colon():
    assert rd.collect_stems(["a:b:c"]) == {"B:c": "a:b:c"}


def test_collect_normalizes_stem():
    assert rd.collect_stems(["前缀:_foo_ "]) == {"Foo": "前缀:_foo_ "}


def test_collect_re_prefix_titles():
    """Re:... 标题也按词干处理（维持现状语义）。"""
    assert rd.collect_stems(["Re:从零开始"]) == {"从零开始": "Re:从零开始"}


# endregion


# region __main__ createonly、跨站防护与模拟
class _NS:
    def __init__(self, canonical, custom=None, aliases=()):
        self.canonical_name = canonical
        self.custom_name = custom
        self.aliases = list(aliases)


class _FakeRDPage:
    def __init__(self, site, title, saves, redirects, conflict_stems, ns=0):
        self.site = site
        self._title = title
        self.text = ""
        self._saves = saves
        self._redirects = redirects
        self._conflict_stems = conflict_stems
        self._ns = ns

    def namespace(self):
        return self._ns

    def title(self):
        return self._title

    def save(self, **kwargs):
        self._saves.append((self._title, self.site, self.text, kwargs))
        if self._title in self._conflict_stems:
            import pywikibot.exceptions

            raise pywikibot.exceptions.PageCreatedConflictError(0)

    def set_redirect_target(self, target, **kwargs):
        self._redirects.append((self._title, kwargs))
        import pywikibot.exceptions

        if getattr(target, "site", self.site) != self.site:
            raise pywikibot.exceptions.InterwikiRedirectPageError(
                cast(Any, self), cast(Any, target)
            )
        self.text = f"#REDIRECT [[{target.title()}]]"
        self.save(**kwargs)


def _run_rd_main(monkeypatch, titles, simulate=False, conflict_stems=()):

    zh_site = SimpleNamespace(
        code="zh",
        namespaces={
            0: _NS(""),
            2: _NS("User"),
            6: _NS("File"),
            10: _NS("Template"),
            14: _NS("Category", aliases=["分类"]),
        },
        family=SimpleNamespace(langs={"zh": None, "en": None}),
        siteinfo={"interwikimap": [{"prefix": "wikipedia"}, {"prefix": "en"}]},
    )
    en_site = SimpleNamespace(code="en", __str__=lambda s: "en")
    saves, redirects, warnings, infos = [], [], [], []

    def fake_page(site, title):
        # 模拟 pywikibot Link 对跨语言前缀的解析：en: 会指向外站 Site
        page_site = en_site if title.lower().startswith("en:") else site
        ns = 0
        for ns_id, name in ((2, "user:"), (6, "file:"), (10, "template:")):
            if title.lower().startswith(name):
                ns = ns_id
        return _FakeRDPage(
            page_site, title, saves, redirects, set(conflict_stems), ns=ns
        )

    class FakeFactory:
        def handle_args(self, args):
            return []

        def getCombinedGenerator(self, *args, **kwargs):
            return iter(SimpleNamespace(title=lambda t=t: t) for t in titles)

    zh_site.allpages = lambda **kwargs: []
    monkeypatch.setattr(rd, "GeneratorFactory", FakeFactory)
    monkeypatch.setattr(rd, "script_args", lambda factory: False)
    monkeypatch.setattr(rd, "zh_site", lambda: zh_site)
    monkeypatch.setattr(rd.pwb, "Page", fake_page)
    monkeypatch.setattr(rd.pwb, "info", lambda *a: infos.append(" ".join(map(str, a))))
    monkeypatch.setattr(
        rd.pwb, "warning", lambda *a: warnings.append(" ".join(map(str, a)))
    )
    monkeypatch.setattr(rd.config, "simulate", simulate)
    rd.main()
    return saves, redirects, warnings, infos


def test_redirect_createonly_and_conflict_continues(monkeypatch):
    saves, redirects, _warnings, _ = _run_rd_main(
        monkeypatch,
        ["角色:Alpha", "Re:Gamma"],
        conflict_stems={"Alpha"},
    )
    # 每个保存都只允许新建（旧版 set_redirect_target 不传 createonly 会覆盖并发页）
    assert saves, "应通过 createonly 保存新重定向"
    assert all(kw.get("createonly") is True for _, _, _, kw in saves)
    saved_titles = [t for t, site, _, kw in saves if kw.get("createonly")]
    assert "Gamma" in saved_titles  # 一个冲突不阻断后续词干
    assert redirects == []


def test_redirect_skips_cross_site_stems(monkeypatch):
    saves, redirects, _warnings, _ = _run_rd_main(
        monkeypatch,
        ["角色:en:Beta", "角色:Safe"],
    )
    assert all(site.code == "zh" for _, site, _, _ in saves)
    saved_titles = [t for t, _, _, _ in saves]
    assert "Safe" in saved_titles
    assert all(not t.lower().startswith("en:") for t in saved_titles)
    assert redirects == []


def test_redirect_simulate_never_saves(monkeypatch):
    saves, redirects, _, infos = _run_rd_main(
        monkeypatch,
        ["角色:Alpha"],
        simulate=True,
    )
    assert saves == []
    assert redirects == []
    assert infos


def test_save_new_redirect_rejects_cross_site_target(monkeypatch):
    saves = []
    zh_site = SimpleNamespace(
        code="zh",
        namespaces={0: _NS("")},
        family=SimpleNamespace(langs={"zh", "en"}),
        siteinfo={"interwikimap": []},
    )
    en_site = SimpleNamespace(code="en")

    def fake_page(site, title):
        page_site = en_site if title.lower().startswith("en:") else site
        return _FakeRDPage(page_site, title, saves, [], set())

    monkeypatch.setattr(rd.pwb, "Page", fake_page)
    monkeypatch.setattr(rd.pwb, "warning", lambda *a: None)
    assert rd.save_new_redirect(zh_site, "Safe", "en:Foreign") is False
    assert saves == []
