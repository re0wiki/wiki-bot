"""F05：template 普通替换/移除只改活动模板，不改禁用区与注释中的示例源码。"""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from repo_loader import load_module

import pywikibot as pwb
from pywikibot import config
from pywikibot.exceptions import NoPageError
from pywikibot.site import BaseSite, Namespace
from src.jobs.jobs import jobs
from src.jobs.run_job import build_cmd
from src.tools.audit_translation_log import _load_replace_module

# editable 安装不暴露顶层 scripts 包；只在加载 template 时绑定同一 fork 的真实依赖。
with pytest.MonkeyPatch.context() as _imports:
    _imports.setitem(sys.modules, "scripts.replace", _load_replace_module())
    template = load_module("fork_template", "pwb/scripts/template.py")

_JOB_MAP = {job.name: job for job in jobs}
_replace_args = _JOB_MAP["template"].cmd[1:]
REPLACE_PAIRS = tuple(zip(_replace_args[::2], _replace_args[1::2]))
_remove_cmd = _JOB_MAP["template-remove"].cmd
assert _remove_cmd[1] == "-remove"
REMOVE_NAMES = tuple(a for a in _remove_cmd[2:] if not a.startswith("-"))
assert len(_replace_args) % 2 == 0 and REPLACE_PAIRS and REMOVE_NAMES


class FakeSite(BaseSite):
    """内存站点：预载正文，editpage 记录写入并核对基线版本。"""

    maxlimit = 50

    def __init__(self):
        super().__init__("zh", "re0")
        self.pages: dict[str, tuple[int, str]] = {}
        self.saved: list[tuple[str, str]] = []
        self.reference_calls: list[str] = []
        self.siteinfo = {
            "case": "first-letter",
            "articlepath": "/zh/wiki/$1",
            "linktrail": "/^()(.*)$/sD",
            "interwikimap": [{"prefix": "en"}],
        }

    @staticmethod
    def _build_namespaces():
        return Namespace.builtin_namespaces() | {
            828: Namespace(828, "Module", case="first-letter")
        }

    def namespace(self, ns):
        return self.namespaces[ns].canonical_name

    def mediawiki_message(self, key):
        return ", "

    def linktrail(self):
        return ""

    def getmagicwords(self, word):
        return [word]

    def has_extension(self, name):
        return False

    def _interwiki_urls(self, only_article_suffixes=False):
        return []

    def interwiki(self, prefix):
        raise KeyError(prefix)

    def isInterwikiLink(self, text):
        return text.partition(":")[0].lower() in ("en", "de", "fr", "es")

    def user(self):
        return "IchiSanNi"

    def logged_in(self):
        return True

    def login(self, *args, **kwargs):
        return None

    def loadpageinfo(self, page):
        title = page.title(with_section=False)
        page._pageid = int(title in self.pages)
        if page._pageid:
            revid, text = self.pages[title]
            page.latest_revision_id = revid
            page._isredir = False
            page._revisions[revid] = SimpleNamespace(text=text, revid=revid)

    def loadrevisions(self, page, **kwargs):
        self.loadpageinfo(page)
        if not page.exists():
            raise NoPageError(page)

    def page_isredirect(self, page):
        return page.exists() and page._isredir

    def preloadpages(self, pages, **kwargs):
        for page in pages:
            self.loadpageinfo(page)
            yield page

    def editpage(self, page, **kwargs):
        assert page.site is self and page.site.code == "zh"
        name = page.title()
        revid, _ = self.pages[name]
        if "baserevid" in kwargs:
            assert kwargs["baserevid"] == revid
        text = page.text.rstrip("\n")
        self.saved.append((name, text))
        self.pages[name] = (revid + 1, text)
        return True


@pytest.fixture
def fake_site(monkeypatch):
    site = FakeSite()
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: site)
    monkeypatch.setattr(pwb, "_sites", {})
    monkeypatch.setattr(pwb.bot, "writeToCommandLogFile", lambda: None)
    monkeypatch.setattr(pwb.bot, "init_handlers", lambda: None)
    monkeypatch.setattr(pwb.bot, "_stdout", Mock())
    monkeypatch.setattr(pwb.bot, "_log", Mock())
    monkeypatch.setattr(pwb, "log", Mock())
    monkeypatch.setattr(pwb, "showDiff", Mock())
    monkeypatch.setattr(pwb, "info", Mock())
    monkeypatch.setattr(pwb, "warning", Mock())
    monkeypatch.setattr(pwb, "error", Mock())
    monkeypatch.setattr(pwb, "output", Mock(), raising=False)
    monkeypatch.setattr(pwb, "stopme", Mock())
    monkeypatch.setattr(pwb.Page, "botMayEdit", lambda page: True)
    monkeypatch.setattr(pwb.Page, "has_permission", lambda page: True)
    monkeypatch.setattr(pwb.Page, "isDisambig", lambda page: False)
    monkeypatch.setattr(pwb.Page, "properties", lambda *a, **kw: {})
    monkeypatch.setattr(
        pwb,
        "input_yn",
        lambda *a, **kw: pytest.fail("目标模板已存在，不应出现交互确认"),
    )
    monkeypatch.setattr(config, "cosmetic_changes", False)
    monkeypatch.setattr(config, "simulate", False)
    monkeypatch.setattr(
        template.i18n, "twtranslate", lambda *a, **kw: "bot: %(description)s"
    )
    return site


def _mock_references(monkeypatch, site, old_full_title, titles):
    def get_references(page, *args, **kwargs):
        site.reference_calls.append(page.title())
        assert kwargs.get("only_template_inclusion") is True
        assert kwargs.get("follow_redirects") is False
        if page.title() == old_full_title:
            return iter(pwb.Page(site, t) for t in titles)
        return iter(())

    monkeypatch.setattr(pwb.Page, "getReferences", get_references)


def _run_job(monkeypatch, job_name):
    job = _JOB_MAP[job_name]
    cmd = build_cmd(job.cmd)[2:]
    assert cmd[0] == "template" and cmd[-1] == "-always"
    monkeypatch.setattr(pwb, "argvu", cmd)
    template.main(*cmd[1:])


def _protected_examples(sample: str) -> str:
    return "\n".join(
        [
            f"<nowiki>{sample}</nowiki>",
            f"<pre>{sample}</pre>",
            f'<source lang="wikitext">{sample}</source>',
            f'<syntaxhighlight lang="wikitext">{sample}</syntaxhighlight>',
            f"<!--\n{sample}\n-->",
        ]
    )


def _populate_targets(site):
    for _, target_name in REPLACE_PAIRS:
        target = pwb.Page(site, target_name, ns=10).title()
        site.pages[target] = (1, "模板说明")


@pytest.mark.parametrize(("old", "new"), REPLACE_PAIRS)
def test_replace_changes_active_and_keeps_disabled_examples(
    fake_site, monkeypatch, old, new
):
    """全部实际旧→新对：多行与单行真调用改名，五类禁用区示例逐字不变。"""
    site = fake_site
    active_old = f"{{{{{old}|name=测试}}}}\n{{{{{old}\n| name = 多行\n}}}}"
    # MultiTemplateMatchBuilder 的尾部 \s* 吸收闭合前换行（上游既有行为）。
    active_new = f"{{{{{new}|name=测试}}}}\n{{{{{new}\n| name = 多行}}}}"
    protected = "\n示例源码：\n" + _protected_examples(active_old)
    source = active_old + protected
    expected = active_new + protected

    for title in ("A", "B", "C"):
        site.pages[title] = (10, source)
    _populate_targets(site)
    old_full = pwb.Page(site, old, ns=10).title()
    _mock_references(monkeypatch, site, old_full, ("A", "B", "C"))

    _run_job(monkeypatch, "template")

    assert old_full in site.reference_calls
    assert sorted(name for name, _ in site.saved) == ["A", "B", "C"]
    for title in ("A", "B", "C"):
        assert site.pages[title] == (11, expected.rstrip("\n"))


@pytest.mark.parametrize("name", REMOVE_NAMES)
def test_remove_deletes_active_and_keeps_disabled_examples(
    fake_site, monkeypatch, name
):
    """实际删除集合三个模板：独立行/多行/行内真调用删除，禁用区原样保留。"""
    site = fake_site
    active_old = f"{{{{{name}}}}}\n{{{{{name}\n| a = 1\n}}}}\n正文 {{{{{name}}}}} 正文"
    sample = f"{{{{{name}}}}}\n{{{{{name}\n| a = 1\n}}}}"
    protected = "\n示例源码：\n" + _protected_examples(sample)
    source = active_old + protected
    expected = ("正文 正文" + protected).rstrip("\n")

    for title in ("A", "B", "C"):
        site.pages[title] = (10, source)
    old_full = pwb.Page(site, name, ns=10).title()
    _mock_references(monkeypatch, site, old_full, ("A", "B", "C"))

    _run_job(monkeypatch, "template-remove")

    assert old_full in site.reference_calls
    assert sorted(saved for saved, _ in site.saved) == ["A", "B", "C"]
    for title in ("A", "B", "C"):
        assert site.pages[title] == (11, expected)


def test_replace_skips_match_overlapping_nowiki(fake_site, monkeypatch):
    """普通替换不改动与 nowiki 保护区相交的跨区匹配，同页真调用仍替换。"""
    site = fake_site
    cross_line = "跨区 {{Character|a=1<nowiki>示例</nowiki>|b=2}} 尾"
    source = "{{Character|name=测试}}\n" + cross_line
    expected = "{{Infobox character|name=测试}}\n" + cross_line
    site.pages["A"] = (10, source)
    _populate_targets(site)
    _mock_references(monkeypatch, site, "Template:Character", ("A",))

    _run_job(monkeypatch, "template")

    assert site.pages["A"] == (11, expected.rstrip("\n"))


def test_page_with_only_examples_is_not_saved(fake_site, monkeypatch):
    """引用生成器即使送入仅含示例的页面，也不改写、不触发保存。"""
    site = fake_site
    only_examples = _protected_examples("{{Character|name=测试}}")
    active_source = "{{Character|name=测试}}\n" + only_examples
    site.pages["A"] = (10, active_source)
    site.pages["OnlyExample"] = (20, only_examples)
    _populate_targets(site)
    _mock_references(monkeypatch, site, "Template:Character", ("A", "OnlyExample"))

    _run_job(monkeypatch, "template")

    assert [name for name, _ in site.saved] == ["A"]
    assert site.pages["OnlyExample"] == (20, only_examples)
    assert site.pages["A"][1] == (
        "{{Infobox character|name=测试}}\n" + only_examples
    ).rstrip("\n")


def test_subst_branch_keeps_substitution_and_ref_exception(fake_site, monkeypatch):
    """-subst 分支保持原有替换格式与 ref 内不替换约定。"""
    site = fake_site
    source = "{{Character|name=测试}}<ref>{{Character|name=测试}}</ref>"
    expected = "{{subst:Character|name=测试}}<ref>{{Character|name=测试}}</ref>"
    site.pages["A"] = (10, source)
    _mock_references(monkeypatch, site, "Template:Character", ("A",))

    monkeypatch.setattr(pwb, "argvu", ["pwb.py", "template"])
    template.main("Character", "-subst", "-always")

    assert site.pages["A"] == (11, expected)
