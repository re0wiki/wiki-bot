"""常驻任务依赖的 fork 行为：断点、页面例外和逐页编辑摘要。"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event
from unittest.mock import Mock

import pytest
from repo_loader import load_module

import pywikibot as pwb
from pywikibot import config, fixes
from pywikibot.site import BaseSite
from src.tools.audit_translation_log import _load_replace_module


@pytest.mark.parametrize("failure", [RuntimeError, KeyboardInterrupt])
@pytest.mark.parametrize("existing", [False, True])
def test_interwiki_failure_dumps_and_propagates(
    monkeypatch, tmp_path, failure, existing
):
    iw = load_module("fork_interwiki", "pwb/scripts/interwiki.py")
    path = tmp_path / "data" / "interwiki-dumps" / "re0-zh.txt"
    if existing:
        path.parent.mkdir(parents=True)
        path.write_text("[[Existing]]\n", encoding="utf-8")
    site = BaseSite("zh", "re0")
    monkeypatch.setattr(site, "siteinfo", {"mainpage": "Main"}, raising=False)
    monkeypatch.setattr(config, "base_dir", str(tmp_path))
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: site)
    monkeypatch.setattr(pwb, "handle_args", lambda args: args)
    monkeypatch.setattr(pwb, "exception", Mock())
    monkeypatch.setattr(iw.InterwikiBotConfig, "skip", set())

    def fail(bot):
        bot.subjects = [Mock(origin=pwb.Page(site, "Pending"))]
        raise failure("interrupted")

    monkeypatch.setattr(iw.InterwikiBot, "run", fail)
    with pytest.raises(failure, match="interrupted"):
        iw.main("-page:Pending", "-localonly", "-auto", "-force")
    assert path.read_text(encoding="utf-8").splitlines() == (
        ["[[Existing]]", "[[Pending]]"] if existing else ["[[Pending]]"]
    )


@pytest.mark.parametrize("mode", ["failure", "preview", "success", "all"])
def test_interwiki_restore_keeps_unconsumed_checkpoint(monkeypatch, tmp_path, mode):
    iw = load_module("fork_interwiki", "pwb/scripts/interwiki.py")
    path = tmp_path / "data" / "interwiki-dumps" / "re0-zh.txt"
    path.parent.mkdir(parents=True)
    before = b"[[A]]\r\n[[B]]\r\n"
    path.write_bytes(before)
    site = BaseSite("zh", "re0")
    monkeypatch.setattr(site, "siteinfo", {"mainpage": "Main"}, raising=False)
    monkeypatch.setattr(config, "base_dir", str(tmp_path))
    monkeypatch.setattr(config, "simulate", mode == "preview")
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: site)
    monkeypatch.setattr(pwb, "handle_args", lambda args: args)
    monkeypatch.setattr(iw.InterwikiBotConfig, "skip", set())

    def consume(bot):
        first = next(bot.pageGenerator)
        assert first.title() == "A"
        if mode == "failure":
            bot.subjects = [Mock(origin=first)]
            raise RuntimeError("interrupted")
        assert [p.title() for p in bot.pageGenerator] == ["B"]

    monkeypatch.setattr(iw.InterwikiBot, "run", consume)
    if mode == "failure":
        with pytest.raises(RuntimeError, match="interrupted"):
            iw.main("-localonly", "-restore")
    else:
        iw.main("-localonly", "-restore:all" if mode == "all" else "-restore")
    if mode in {"success", "all"}:
        assert not path.exists()
    else:
        assert path.read_bytes() == before


def replace_bot(monkeypatch, name, *, always):
    mod = _load_replace_module()
    rules, _ = mod._build_fix_set(name, deepcopy(fixes.fixes[name]), None)
    for rule in rules:
        rule.compile(False, 0)
    site = BaseSite("zh", "re0")
    monkeypatch.setattr(site, "mediawiki_message", lambda key: ", ", raising=False)
    monkeypatch.setattr(pwb, "showDiff", Mock())
    bot = mod.ReplaceRobot(
        [], rules, site=site, summary="test%(description)s", always=always
    )
    bot.userPut = Mock()
    return bot


def test_rejected_page_does_not_leak_into_next_summary(monkeypatch):
    bot = replace_bot(monkeypatch, "translation", always=False)
    monkeypatch.setattr(pwb, "input_choice", Mock(side_effect=["n", "y"]))
    for title, text in (("A", "贝阿托莉丝"), ("B", "库鲁刚")):
        bot.treat(Mock(title=Mock(return_value=title), text=text))
    bot.userPut.assert_called_once()
    call = bot.userPut.call_args
    assert call.args[2] == "库尔干"
    assert call.kwargs["summary"] == "test (-库鲁刚 +库尔干)"


@pytest.mark.parametrize(
    ("fix", "text"),
    [
        ("translation", "贝阿托莉丝"),
        ("heading", "== Synopsis =="),
        ("para", "| Name = X"),
        ("date", "January 2026"),
    ],
)
def test_fixes_skip_mediawiki_js_but_process_messages(monkeypatch, fix, text):
    bot = replace_bot(monkeypatch, fix, always=True)
    bot.treat(Mock(title=lambda **kw: "MediaWiki:Common.js", text=text))
    bot.userPut.assert_not_called()
    bot.treat(Mock(title=lambda **kw: "MediaWiki:Custom-nav-X/zh-hans", text=text))
    bot.userPut.assert_called_once()


@pytest.mark.parametrize("failure", [None, "server", "connection"])
@pytest.mark.parametrize("restore", [False, True])
def test_interwiki_waits_for_actual_saves(monkeypatch, tmp_path, restore, failure):
    """查下一页时允许异步保存；退出与断点清理必须等到实际结果。"""
    iw = load_module("fork_interwiki", "pwb/scripts/interwiki.py")
    path = tmp_path / "data/interwiki-dumps/re0-zh.txt"
    if restore:
        path.parent.mkdir(parents=True)
        path.write_text("[[A]]\n[[B]]\n", encoding="utf-8")
    site = BaseSite("zh", "re0")
    en = BaseSite("en", "re0")
    monkeypatch.setattr(config, "base_dir", str(tmp_path))
    monkeypatch.setattr(config, "simulate", False)
    monkeypatch.setattr(config, "cosmetic_changes", False)
    monkeypatch.setattr(site, "siteinfo", {"mainpage": "Main"}, raising=False)
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: site)
    monkeypatch.setattr(pwb, "handle_args", lambda args: args)
    monkeypatch.setattr(pwb, "showDiff", Mock())
    messages = Mock()
    monkeypatch.setattr(pwb, "info", messages)
    monkeypatch.setattr(config, "max_queue_size", 2)
    monkeypatch.setattr(pwb.Page, "botMayEdit", lambda page: True)
    monkeypatch.setattr(iw.InterwikiBotConfig, "skip", set())
    monkeypatch.setattr(iw, "botMayEdit", lambda page: True)
    monkeypatch.setattr(
        iw, "compareLanguages", lambda *a: ("add en", "test", [en], [], [])
    )
    monkeypatch.setattr(
        iw.textlib, "replaceLanguageLinks", lambda t, *a, **kw: t + "\n[[en:X]]"
    )
    second_queued = Event()
    writes = []

    def edit(page, **options):
        assert options["nocreate"] and "[[en:X]]" in page.text
        assert second_queued.wait(timeout=5), "异步写入不应阻塞下一页取数"
        writes.append(page.title())
        if page.title() == "B" and failure:
            if failure == "server":
                raise pwb.exceptions.ServerError("offline failure")
            raise ConnectionError("offline failure")
        return True

    monkeypatch.setattr(site, "editpage", edit, raising=False)

    def one_query(bot):
        assert bot.conf.asynchronous
        pages = (
            list(bot.pageGenerator) if restore else [pwb.Page(site, x) for x in "AB"]
        )
        bot.pageGenerator = None
        for page in pages:
            page._pageid = 1
            monkeypatch.setattr(page, "get", lambda: "正文")
            monkeypatch.setattr(page, "iterlanglinks", lambda: iter(()))
            sub = iw.Subject(origin=page, conf=bot.conf)
            sub.isDone = lambda: True
            sub._fetch_text = lambda p: "正文"
            sub.finish = lambda s=sub, p=page: s.replaceLinks(
                p, {site: p, en: pwb.Page(en, "X")}
            )
            bot.subjects.insert(0, sub)
            if page.title() == "B":
                submit = sub.finish

                def last(submit=submit):
                    submit()
                    second_queued.set()

                sub.finish = last

    monkeypatch.setattr(iw.InterwikiBot, "oneQuery", one_query)
    # 旧实现的后台请求也限制在测试生命周期内。
    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(pwb, "async_request", worker.submit)
        args = [
            "-localonly",
            "-async",
            "-auto",
            "-force",
            "-restore" if restore else "-page:A",
        ]
        if failure:
            errors = (pwb.exceptions.OtherPageSaveError, ConnectionError)
            with pytest.raises(errors, match="offline failure"):
                iw.main(*args)
            assert path.read_text(encoding="utf-8").splitlines() == ["[[B]]"]
            assert not any(
                "terminated successfully" in str(c) for c in messages.call_args_list
            )
        else:
            iw.main(*args)
            assert not path.exists()
        assert writes == ["A", "B"]
        if failure:
            failure = None
            restore = True
            iw.main("-localonly", "-async", "-auto", "-force", "-restore")
            assert writes == ["A", "B", "B"] and not path.exists()


@pytest.mark.parametrize("failure", [None, "server", "locked"])
def test_replace_cli_distinguishes_rejection_from_server_failure(monkeypatch, failure):
    """走真实 replace -always 和 Page.save，拦截最末端 editpage。"""
    from test_fork_redirect import Wiki, install_site

    from pywikibot.site import Namespace
    from src.jobs.jobs import jobs
    from src.jobs.run_job import build_cmd

    class Site(Wiki):
        @staticmethod
        def _build_namespaces():
            return Namespace.builtin_namespaces() | {
                828: Namespace(828, "Module", case="first-letter")
            }

        def editpage(self, page, **kwargs):
            self.saves.append((page.title(), page.text))
            if page.title() == "A":
                if failure == "server":
                    raise pwb.exceptions.ServerError("server offline")
                if failure == "locked":
                    raise pwb.exceptions.LockedPageError(page)
            return True

    site = Site()
    install_site(site, monkeypatch)
    monkeypatch.setattr(site, "allpages", lambda **kw: iter(()), raising=False)
    monkeypatch.setattr(site, "mediawiki_message", lambda key: ", ", raising=False)
    monkeypatch.setattr(site, "login", Mock(), raising=False)
    site.pages = {t: (1, "贝阿托莉丝") for t in ["MediaWiki:Common.js", "A", "B"]}
    monkeypatch.setattr(pwb.Page, "has_permission", lambda page: True)
    monkeypatch.setattr(config, "cosmetic_changes", False)
    mod = _load_replace_module()
    monkeypatch.setattr(
        mod,
        "_build_generator",
        lambda *a, **kw: (pwb.Page(site, t) for t in site.pages),
    )
    treated = []
    treat = mod.ReplaceRobot.treat

    def observe(bot, page):
        treated.append(page.title())
        return treat(bot, page)

    monkeypatch.setattr(mod.ReplaceRobot, "treat", observe)
    cmd = build_cmd(next(j.cmd for j in jobs if j.name == "fix:translation"))
    if failure == "server":
        with pytest.raises(pwb.exceptions.ServerError, match="server offline"):
            mod.main(*cmd[3:])
        assert site.saves == [("A", "碧翠丝")]
    else:
        mod.main(*cmd[3:])
        assert site.saves == [("A", "碧翠丝"), ("B", "碧翠丝")]
    assert "MediaWiki:Common.js" not in treated


def test_cosmetic_links_do_not_open_interwiki_sites(monkeypatch):
    """跨站链接按本地前缀表识别，不能连带跳过同页普通链接的整理。"""
    from pywikibot.cosmetic_changes import CosmeticChangesToolkit
    from pywikibot.site import APISite, Namespace

    monkeypatch.setattr(APISite, "login", Mock())
    site = APISite("zh", "re0")
    monkeypatch.setattr(site, "_build_namespaces", Namespace.builtin_namespaces)
    monkeypatch.setattr(
        site,
        "_siteinfo",
        {
            "case": "first-letter",
            "linktrail": "/^()(.*)$/sD",
            "interwikimap": [
                {
                    "prefix": "w",
                    "local": True,
                    "url": "https://community.fandom.com/wiki/$1",
                },
                {"prefix": "wp", "url": "https://en.wikipedia.org/wiki/$1"},
            ],
        },
    )
    toolkit = CosmeticChangesToolkit(
        pwb.Page(site, "小说:Another World, Another Episode")
    )
    open_site = Mock(return_value=BaseSite("en", "w"))
    monkeypatch.setattr(pwb, "Site", open_site)
    source = (
        "[[w:c:isekai-quartet:Pantagruel|Pantagruel]] [[:WP:Some_Page]] "
        "[[w&#58;Some_Page]] [[wp:Foo%20Bar]] [[en:A_B]] [[File:A_B.png]] "
        "[[角色:甲_乙]] [[Foo|foo]]"
    )
    expected = (
        source.replace("%20", " ").replace("甲_乙", "甲 乙").replace("Foo|foo", "foo")
    )
    assert toolkit.cleanUpLinks(source) == expected
    open_site.assert_not_called()
    # 需要目标站点的调用者仍能正常解析同一条跨站前缀。
    assert pwb.Link("w:c:isekai-quartet:Pantagruel", site).parse_site() == ("w", "en")
    open_site.assert_called_once_with(
        url="https://community.fandom.com/wiki/$1", fam=None
    )


@pytest.mark.parametrize(
    "declaration",
    [
        "[[de:]]\n[[fr:]]",
        "[[PT-BR: ]]",
        "[[de:__]]",
        "[[de:|首页]]",
        "[[de:<!--说明-->]]",
        "<includeonly>[[de:]]</includeonly>",
        "[[de:<includeonly>内容</includeonly>]]",
    ],
)
def test_cosmetic_empty_language_target_preserves_footer(monkeypatch, declaration):
    """即使混有普通语言链接和分类，也只跳过页尾整理，不报错或打开目标站。"""
    from pywikibot import maintenance
    from pywikibot.cosmetic_changes import CANCEL, CosmeticChangesToolkit
    from src.tools.llm_translate import _zh_site

    toolkit = CosmeticChangesToolkit(pwb.Page(_zh_site(), "测试"), ignore=CANCEL.METHOD)
    open_site = Mock(wraps=pwb.Site)
    monkeypatch.setattr(pwb, "Site", open_site)
    source = f"[[en:Other]]\n==标题==\n正文\n{declaration}\n[[Category:首页| ]]"
    assert toolkit.standardizePageFooter(source) == source
    with maintenance.capture() as batch:
        assert toolkit.change(source) == source.replace("==标题==", "== 标题 ==")
    assert not batch.events
    open_site.assert_not_called()


def test_cosmetic_footer_ignores_examples_and_inline_links():
    from pywikibot.cosmetic_changes import CosmeticChangesToolkit
    from src.tools.llm_translate import _zh_site

    toolkit = CosmeticChangesToolkit(pwb.Page(_zh_site(), "测试"))
    body = "正文\n<!--[[de:]]--><nowiki>[[en:]]</nowiki>[[:fr:]][[unknown:]]"
    source = f"[[en:Other]]\n{body}"
    assert toolkit.standardizePageFooter(source) == f"{body}\n\n[[en:Other]]"


@pytest.mark.parametrize(
    ("job", "source", "expected"),
    [
        ("cosmetic", "==标题==\n正文", "== 标题 =="),
        ("noreferences", "正文<ref>来源</ref>", "<references"),
    ],
)
@pytest.mark.parametrize("failure", [None, "server", "locked"])
def test_unattended_saves_are_acknowledged(monkeypatch, job, source, expected, failure):
    """实际任务参数和 Page.save：拒编可跳过，后台系统故障不能假成功。"""
    from test_fork_redirect import Wiki, install_site

    from src.jobs.jobs import jobs
    from src.jobs.run_job import build_cmd

    attempts, committed = [], []

    class Site(Wiki):
        maxlimit = 50

        def allpages(self, *, start, namespace, filterredir):
            return (pwb.Page(self, t) for t in self.pages if int(namespace) == 0)

        def preloadpages(self, pages, **kwargs):
            return super().preloadpages(pages)

        def editpage(self, page, **kwargs):
            attempts.append(page.title())
            assert expected in page.text
            if page.title() == "B":
                if failure == "server":
                    raise pwb.exceptions.ServerError("offline failure")
                if failure == "locked":
                    raise pwb.exceptions.LockedPageError(page)
            committed.append(page.title())
            return True

    site = Site()
    site.pages = {name: (1, source) for name in "ABC"}
    install_site(site, monkeypatch)
    for key, value in {
        "login": Mock(),
        "mediawiki_message": lambda key: ", ",
        "linktrail": lambda: "",
        "getmagicwords": lambda word: [word],
        "has_extension": lambda name: False,
        "siteinfo": {"case": "first-letter", "articlepath": "/zh/wiki/$1"},
    }.items():
        monkeypatch.setattr(site, key, value, raising=False)
    monkeypatch.setattr(pwb.Page, "has_permission", lambda page: True)
    monkeypatch.setattr(pwb.Page, "isDisambig", lambda page: False)
    monkeypatch.setattr(config, "cosmetic_changes", False)
    monkeypatch.setattr(config, "simulate", False)
    cmd = build_cmd(next(j.cmd for j in jobs if j.name == job))
    mod = load_module(f"fork_{job}", f"pwb/scripts/{cmd[2]}.py")
    # 使用真实异步装饰器，并让任何误入队的调用也在替身有效期内执行。
    queued = Mock(side_effect=lambda fn, *args, **kw: fn(*args, **kw))
    monkeypatch.setattr(pwb, "async_request", queued)
    if failure == "server":
        with pytest.raises(pwb.exceptions.ServerError, match="offline failure"):
            mod.main(*cmd[3:])
        assert attempts == ["A", "B"] and committed == ["A"]
    else:
        mod.main(*cmd[3:])
        assert attempts == ["A", "B", "C"]
        assert committed == (["A", "C"] if failure else attempts)
    queued.assert_not_called()


@pytest.mark.parametrize("kind", ["invalid-200", "denied-403", "timeout", "server"])
def test_upload_transport_does_not_retry_an_unconfirmed_write(monkeypatch, kind):
    import requests

    from pywikibot.comms import http
    from pywikibot.data.api import Request
    from pywikibot.exceptions import ClientError, Server504Error, ServerError

    # 在实际 Request 的传输/解码边界注入失败，不能由库在业务回读前重投。
    req = Mock(action="upload", site=Mock(), json_warning=True, _params={})
    if kind in ("timeout", "server"):
        error = Server504Error if kind == "timeout" else ServerError
        send = Mock(side_effect=error("no response"))
        monkeypatch.setattr(http, "request", send)
        with pytest.raises(error):
            Request._http_request(req, False, "/api.php", {}, {}, "")
        send.assert_called_once()
    else:
        response = requests.Response()
        response.status_code = 403 if kind == "denied-403" else 200
        response._content = b"<html>Attention Required!</html>"
        response.request = requests.Request(
            "POST", "https://example.invalid/"
        ).prepare()
        with pytest.raises(ClientError if response.status_code == 403 else ServerError):
            Request._json_loads(req, response)
    req.wait.assert_not_called()
