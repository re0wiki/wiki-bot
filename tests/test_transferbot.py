"""src/scripts/re0_transferbot.py 的测试（不触碰 wiki）。"""

import pytest
from repo_loader import load_module

import pywikibot as pwb
import pywikibot.config

tb = load_module("re0_transferbot", "src/scripts/re0_transferbot.py")


def test_normalize():
    assert tb.normalize("_foo bar_ ") == "Foo bar"


def test_build_text_matches_fork_patch():
    text = tb.build_text("正文", "Rem")
    assert text.startswith("{{Init}}\n{{To do}}\n正文")
    assert text.endswith("[[en:Rem]]\n[[Category:新搬运待整理]]")


def test_build_summary_matches_fork_i18n():
    assert tb.build_summary("Rem") == "自[[en:Rem]]搬运页面"


def test_build_text_strips_en_categories():
    """en 源码的分类行在搬运时剥除（en 分类在 zh 必为红链）。"""
    text = tb.build_text("正文\n[[Category:Foo]]\n[[Category:Bar| ]]\n", "Rem")
    assert "Category:Foo" not in text
    assert "Category:Bar" not in text
    assert text.endswith("[[en:Rem]]\n[[Category:新搬运待整理]]")


def test_strip_en_categories_keeps_content():
    assert tb.strip_en_categories("a\nb\n") == "a\nb\n"


def test_strip_category_inline_keeps_text_and_handles_crlf_case():
    src = (
        "正文[[Category:Foo]]另见[[Other]]\r\n"
        "[[category:bar]]\r\n"
        "[[CATEGORY:Baz| ]]\n"
        "<!-- [[Category:注释内]] -->\r\n"
        "<nowiki>[[Category:例子内]]</nowiki>\r\n"
    )
    out = tb.strip_en_categories(src)
    assert "正文另见[[Other]]\r\n" in out
    assert "[[Category:Foo]]" not in out
    assert "bar" not in out.lower()
    assert "Category:Baz" not in out
    assert "<!-- [[Category:注释内]] -->\r\n" in out
    assert "<nowiki>[[Category:例子内]]</nowiki>\r\n" in out
    assert out.count("\r") == out.count("\r\n")
    assert not out.startswith("\r\n\r\n")


def test_strip_category_standalone_lines_cleanly_removed():
    out = tb.strip_en_categories("正文\r\n[[Category:A]]\r\n[[category:B]]\r\n尾段")
    assert out == "正文\r\n尾段"


def test_strip_category_keeps_inline_comment_nowiki_and_multiline_comment():
    src = (
        "[[Category:Foo]]<!-- 同行注释 -->\r\n"
        "[[Category:Bar]] <!-- 多行注释起点\n仍在注释里 [[Category:Keep]] -->尾\r\n"
        "<nowiki>[[Category:Raw]]</nowiki> [[Category:Baz]]\r\n"
        "[[Category:Solo]]\r\n"
        "尾行\r\n"
    )
    out = tb.strip_en_categories(src)
    assert (
        "<!-- 同行注释 -->\r\n"
        " <!-- 多行注释起点\n仍在注释里 [[Category:Keep]] -->尾\r\n"
        "<nowiki>[[Category:Raw]]</nowiki> \r\n"
        "尾行\r\n"
    ) == out


def _page_dict(title, text, missing=False):
    if missing:
        return {"title": title, "missing": True}
    return {
        "title": title,
        "revisions": [{"slots": {"main": {"content": text}}}],
    }


def test_collect_covered_conflict_skips_and_resolves_en_redirect(monkeypatch):
    zh_texts = {
        "角色:甲": "[[en:Foo]]",
        "角色:乙": "[[en:Foo_old]]",
        "角色:丙": "<!-- [[en:Ghost]] -->\n[[en:Solo]]",
        "角色:丁": "<nowiki>[[en:Now]]</nowiki>",
    }
    en_final = {
        "Foo": ("Foo", "Foo body"),
        "Foo_old": ("Foo", "Foo body"),  # en 重定向到终态 Foo
        "Solo": ("Solo", "Solo body"),
    }
    warnings = []

    monkeypatch.setattr(
        tb,
        "read_namespace",
        lambda site, ns, **kw: {t: _page_dict(t, txt) for t, txt in zh_texts.items()},
    )
    monkeypatch.setattr(
        tb,
        "query_pages",
        lambda site, titles, **params: {
            t: _page_dict(en_final[t][0], en_final[t][1])
            for t in titles
            if t in en_final
        },
    )
    monkeypatch.setattr(
        pwb, "warning", lambda *a: warnings.append(" ".join(map(str, a)))
    )

    res = tb.collect_covered(object(), object())
    covered = res.covered if hasattr(res, "covered") else res
    assert "Foo" not in covered  # 多页争同 en，跳过
    assert covered.get("Solo") == "角色:丙"
    assert "Ghost" not in covered and "Now" not in covered
    joined = "\n".join(warnings)
    assert "角色:甲" in joined and "角色:乙" in joined


def test_incomplete_coverage_must_not_authorize_a_copy(monkeypatch):
    monkeypatch.setattr(
        tb, "read_namespace", lambda *a, **k: {"甲": _page_dict("甲", "[[en:X]]")}
    )

    def incomplete(*args, **kwargs):
        raise ValueError("标题未对账")

    monkeypatch.setattr(tb, "query_pages", incomplete)
    with pytest.raises(ValueError, match="标题未对账"):
        tb.collect_covered(object(), object())


class FakeTitlePage:
    def __init__(self, title, text=""):
        self._title = title
        self.text = text

    def title(self):
        return self._title


class FakeSite:
    def __init__(self, kind, en_list=("Covered", "Copy")):
        self.kind = kind
        self.en_list = list(en_list)
        self.zh_existing = set()

    def allpages(self, **kwargs):
        if self.kind == "en":
            return [FakeTitlePage(t) for t in self.en_list]
        return [FakeTitlePage(t) for t in sorted(self.zh_existing)]


def run_transfer(
    monkeypatch,
    conflict=None,
    simulate=False,
    en_list=("Covered", "Copy"),
    en_redirects=None,
    en_texts=None,
    en_namespaces=None,
    zh_covered=None,
    ns_style="int",
    infos=None,
):
    from pywikibot.site import Namespace

    en = FakeSite("en", en_list=en_list)
    zh = FakeSite("zh")
    calls = []
    query_calls = []
    warnings = []

    if zh_covered is None:
        zh_covered = {"角色:已有": "[[en:Covered]]"}

    def fake_read_namespace(site, namespace, *, filterredir=None, categories=False):
        if site.kind == "zh":
            return {t: _page_dict(t, txt) for t, txt in zh_covered.items()}
        return {}

    def fake_query_pages(site, titles, **params):
        query_calls.append((site.kind, list(titles), params))
        out = {}
        for t in titles:
            if site.kind == "zh":
                out[t] = (
                    _page_dict(t, "", missing=False)
                    if t in zh.zh_existing
                    else _page_dict(t, "", missing=True)
                )
            else:
                final = (en_redirects or {}).get(t, t)
                content = (en_texts or {}).get(final, "正文")
                out[t] = _page_dict(final, content)
                out[t]["ns"] = (en_namespaces or {}).get(final, 0)
        return out

    class FakePage(FakeTitlePage):
        def __init__(self, title, site=zh):
            super().__init__(title)
            self.site = (
                FakeSite("other")
                if title.partition(":")[0].lower() in ("en", "wikipedia")
                else site
            )
            prefix = title.partition(":")[0]
            self._ns = {
                "Template": 10,
                "模板": 10,
                "User": 2,
                "用户": 2,
                "Category": 14,
                "分类": 14,
            }.get(prefix, 0)

        def namespace(self):
            if ns_style == "int":
                return self._ns
            return Namespace(self._ns)

        def save(self, **kwargs):
            calls.append((self._title, self.text, kwargs))
            if self._title == conflict:
                raise pwb.exceptions.PageCreatedConflictError(0)

    monkeypatch.setattr(tb, "script_args", lambda: False)
    monkeypatch.setattr(tb, "zh_site", lambda: zh)
    monkeypatch.setattr(
        pwb, "Site", lambda lang="zh", family=None: en if lang == "en" else zh
    )
    monkeypatch.setattr(pwb, "Page", lambda site, title: FakePage(title, site))
    monkeypatch.setattr(pwb.config, "simulate", simulate)
    monkeypatch.setattr(tb, "read_namespace", fake_read_namespace)
    monkeypatch.setattr(tb, "query_pages", fake_query_pages)
    if infos is None:
        monkeypatch.setattr(pwb, "info", lambda *args: None)
    else:
        monkeypatch.setattr(pwb, "info", lambda *a: infos.append(" ".join(map(str, a))))
    monkeypatch.setattr(
        pwb, "warning", lambda *args: warnings.append(" ".join(map(str, args)))
    )
    tb.main()
    return calls, query_calls, warnings


def test_new_pages_use_createonly(monkeypatch):
    calls, _, _ = run_transfer(monkeypatch)
    assert [title for title, _, _ in calls] == ["Covered", "Copy"]
    assert all(kwargs["createonly"] is True for _, _, kwargs in calls)


def test_created_conflict_does_not_stop_later_pages(monkeypatch):
    calls, _, _ = run_transfer(monkeypatch, conflict="Covered")
    assert [title for title, _, _ in calls] == ["Covered", "Copy"]


def test_transferbot_simulate_performs_zero_saves(monkeypatch):
    calls, _, _ = run_transfer(monkeypatch, simulate=True)
    assert calls == []


def test_transferbot_en_redirect_resolves_to_final_target(monkeypatch):
    calls, query_calls, _ = run_transfer(
        monkeypatch,
        en_list=["Alias"],
        en_redirects={"Alias": "Final"},
        en_texts={"Final": "终态正文"},
    )
    # 只搬终态标题一次，来源链接与正文取自终态，不重复、不错名。
    assert [title for title, _, _ in calls] == ["Final"]
    assert "终态正文" in calls[0][1]
    assert "[[en:Final]]" in calls[0][1]
    assert any(q[2].get("redirects") == "1" for q in query_calls)


def test_transferbot_does_not_copy_claimed_final_title(monkeypatch):
    calls, queries, _ = run_transfer(
        monkeypatch, en_list=["Alias"], en_redirects={"Alias": "Covered"}
    )
    assert calls == []
    assert all("redirects" not in params for site, _, params in queries if site == "zh")


def test_transferbot_conflict_en_skips_both_copy_and_redirect(monkeypatch):
    calls, _, warnings = run_transfer(
        monkeypatch,
        en_list=["Disputed", "Copy"],
        zh_covered={
            "角色:甲": "[[en:Disputed]]",
            "角色:乙": "[[en:Disputed|别名]]",
        },
    )
    titles = [t for t, _, _ in calls]
    assert "Disputed" not in titles  # 不建猜测目标的重定向，也不重复搬内容
    assert "Copy" in titles  # 其它无争议页照常处理
    assert any("角色:甲" in w and "角色:乙" in w for w in warnings)


def test_transferbot_redirect_to_template_or_user_is_not_created(monkeypatch):
    """en ns0 原始枚举后 follow redirect 到模板/用户空间终态，禁止在 zh 建页。"""
    calls, _, warnings = run_transfer(
        monkeypatch,
        en_list=["AliasTpl", "AliasUser", "Copy"],
        en_redirects={
            "AliasTpl": "Template:Fixture",
            "AliasUser": "User:Someone",
        },
        en_texts={"Template:Fixture": "{{fixture}}", "User:Someone": "用户页"},
    )
    titles = [t for t, _, _ in calls]
    assert titles == ["Copy"]
    assert warnings


@pytest.mark.parametrize(
    "bad_title",
    ["Template:Bad", "模板:Bad", "User:Bad", "用户:Bad", "Category:Bad", "en:Inter"],
)
def test_transferbot_both_creation_paths_guard_site_and_namespace(
    monkeypatch, bad_title
):
    """重定向创建与正文搬运两条路径都检查 zh 解析后的 site 与 namespace。"""
    # 1. 正文搬运路径：未经认领，直接搬内容。
    calls, _, _ = run_transfer(
        monkeypatch, en_list=[bad_title, "角色:合法前缀"], zh_covered={}
    )
    assert [t for t, _, _ in calls] == ["角色:合法前缀"]

    # 2. 建重定向路径：zh 正文以 [[en:bad_title]] 认领缺失标题。
    calls, _, _ = run_transfer(
        monkeypatch,
        en_list=[bad_title, "术语:合法重定向"],
        zh_covered={
            "目标甲": f"[[en:{bad_title}]]",
            "目标乙": "[[en:术语:合法重定向]]",
        },
    )
    assert [t for t, _, _ in calls] == ["术语:合法重定向"]
    assert calls[0][1].startswith("#REDIRECT")


def test_transferbot_simulate_keeps_valid_pseudo_prefix_and_skips_unmanaged(
    monkeypatch,
):
    """dry-run 不保存，伪前缀正常报告将搬运，越界目标仍不进入搬运计划。"""
    infos = []
    monkeypatch.setattr(tb.pwb, "info", lambda *a: infos.append(" ".join(map(str, a))))
    calls, _, _ = run_transfer(
        monkeypatch,
        simulate=True,
        en_list=["角色:新角色", "Template:Skip"],
        zh_covered={},
        infos=infos,
    )
    assert calls == []
    assert any("将搬运 角色:新角色" in line for line in infos)
    assert not any("Template:Skip" in line and "将搬运" in line for line in infos)


@pytest.mark.parametrize("ns_style", ["int", "namespace_obj"])
def test_transferbot_namespace_return_types_supported(monkeypatch, ns_style):
    """同时核对 Namespace 和整数命名空间。"""
    calls, _, _ = run_transfer(
        monkeypatch,
        en_list=["Template:Skip", "Copy"],
        zh_covered={},
        ns_style=ns_style,
    )
    assert [t for t, _, _ in calls] == ["Copy"]


def test_foreign_namespace_is_not_zh_main_even_if_prefix_is_local_unknown(monkeypatch):
    calls, _, _ = run_transfer(
        monkeypatch,
        en_list=["Alias", "Copy"],
        en_redirects={"Alias": "EnProject:Index"},
        en_namespaces={"EnProject:Index": 4},
    )
    assert [title for title, _, _ in calls] == ["Copy"]
