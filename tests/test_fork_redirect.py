"""真实 redirect br 参数及修复/删除分流；站点数据与最终写入均在内存。"""

from itertools import pairwise
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from repo_loader import load_module

import pywikibot as pwb
from pywikibot import maintenance
from pywikibot.exceptions import IsNotRedirectPageError, NoPageError
from pywikibot.site import BaseSite
from src.jobs.jobs import jobs
from src.jobs.run_job import build_cmd

redirect = load_module("fork_redirect", "pwb/scripts/redirect.py")


class Wiki(BaseSite):
    def __init__(self):
        super().__init__("zh", "re0")
        self.pages = {"A": (1, "#REDIRECT [[B#章节]]\n<!-- keep -->")}
        self.moves = {}
        self.after_lookup = None
        self.delete = Mock()
        self.saves = []

    def namespace(self, ns):
        return self.namespaces[ns].canonical_name

    def has_right(self, right):
        return right == "delete"

    def broken_redirects(self):
        yield pwb.Page(self, "A")

    def preloadpages(self, pages):
        for page in pages:
            self.loadpageinfo(page)
            yield page

    def data_repository(self):
        return None

    def loadpageinfo(self, page):
        title = page.title(with_section=False)
        page._pageid = int(title in self.pages)
        if page._pageid:
            revid, text = self.pages[title]
            page.latest_revision_id = revid
            page._isredir = bool(self.redirect_regex.match(text))
            page._revisions[revid] = SimpleNamespace(text=text, revid=revid)

    def loadrevisions(self, page, **kwargs):
        self.loadpageinfo(page)
        if not page.exists():
            raise NoPageError(page)

    def page_isredirect(self, page):
        return page.exists() and page._isredir

    def getredirtarget(self, page, **kwargs):
        if not page.isRedirectPage():
            raise IsNotRedirectPageError(page)
        match = self.redirect_regex.match(page.text)
        assert match is not None
        return pwb.Page(self, match[1])

    def logevents(self, *, logtype, page, total):
        assert logtype == "move" and total == 1
        target = self.moves.get(page.title(with_section=False))
        if self.after_lookup:
            change, self.after_lookup = self.after_lookup, None
            change()
        if target:
            yield SimpleNamespace(target_page=pwb.Page(self, target))


def install_site(site, monkeypatch):
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: site)
    monkeypatch.setattr(pwb, "_sites", {})
    monkeypatch.setattr(pwb.bot, "writeToCommandLogFile", lambda: None)
    monkeypatch.setattr(pwb.bot, "init_handlers", lambda: None)
    monkeypatch.setattr(pwb, "showDiff", Mock())
    monkeypatch.setattr(pwb, "info", Mock())
    monkeypatch.setattr(redirect.i18n, "twtranslate", lambda s, key, *a, **kw: key)
    monkeypatch.setattr(pwb.Page, "botMayEdit", lambda page: True)
    monkeypatch.setattr(pwb, "stopme", Mock())


@pytest.fixture
def wiki(monkeypatch):
    site = Wiki()
    install_site(site, monkeypatch)
    monkeypatch.setattr(
        pwb.Page, "_save", lambda page, **kw: site.saves.append((page.text, kw))
    )
    return site


def run(*, delete=True):
    job = next(job for job in jobs if job.name == "redirect-br")
    command = build_cmd(job.cmd)[2:]
    assert command == ["redirect", "br", "-delete", "-always"]
    if not delete:
        command.remove("-delete")
    redirect.main(*command[1:])


@pytest.mark.parametrize("moved", [False, True])
def test_unrecoverable_redirect_still_deleted_only_with_permission(wiki, moved):
    if moved:
        wiki.moves["B"] = "C"
    run(delete=False)
    wiki.delete.assert_not_called()
    run()
    wiki.delete.assert_called_once()
    assert wiki.delete.call_args.args[0].title() == "A"
    assert not wiki.saves


@pytest.mark.parametrize("chain", [{"B": "D"}, {"B": "C", "C": "D"}])
def test_moved_target_repaired_preserving_section_and_suffix(wiki, chain):
    wiki.moves = chain
    wiki.pages["D"] = (2, "正文")
    run()
    wiki.delete.assert_not_called()
    [(text, options)] = wiki.saves
    assert text == "#REDIRECT [[D#章节]]\n<!-- keep -->"
    assert options["baserevid"] == 1 and options["nocreate"] is True


@pytest.mark.parametrize("delete", [True, False])
def test_refused_repair_never_degrades_to_deletion(wiki, monkeypatch, delete):
    wiki.moves["B"] = "C"
    wiki.pages["C"] = (2, "正文")
    monkeypatch.setattr(pwb.Page, "botMayEdit", lambda page: False)
    run(delete=delete)
    wiki.delete.assert_not_called()
    assert not wiki.saves


@pytest.mark.parametrize("target", ["A", "B", "Template:T"])
def test_loop_or_other_namespace_is_not_a_missing_target(wiki, target):
    wiki.moves = {"B": "C", "C": target}
    wiki.pages["Template:T"] = (2, "模板")
    with maintenance.capture() as batch:
        run()
    assert batch.completed
    assert len(batch.events) == 1
    kind, source, dest, reason = batch.events[0]
    assert (kind, source, dest) == ("redirect", "A", "B#章节")
    assert reason == (
        "UnsupportedPageError" if ":" in target else "CircularRedirectError"
    )
    wiki.delete.assert_not_called()
    assert not wiki.saves


@pytest.mark.parametrize("repair", [True, False])
@pytest.mark.parametrize(
    "new_text",
    ["人工正文", "#REDIRECT [[X]]", "#REDIRECT [[B#章节]]\n<!-- keep -->", None],
)
def test_changed_source_is_neither_repaired_nor_deleted(wiki, repair, new_text):
    if repair:
        wiki.moves["B"] = "C"
        wiki.pages["C"] = (2, "正文")

    def edit():
        if new_text is None:
            del wiki.pages["A"]
        else:
            wiki.pages["A"] = (3, new_text)

    wiki.after_lookup = edit
    run()
    wiki.delete.assert_not_called()
    assert not wiki.saves


@pytest.mark.parametrize("change", ["created", "moved", "error"])
def test_target_rechecked_before_deletion(wiki, change):
    def update():
        if change == "created":
            wiki.pages["B"] = (2, "新建")
        elif change == "moved":
            wiki.moves["B"] = "D"
            wiki.pages["D"] = (2, "新目标")
        else:
            raise ConnectionError("move history unavailable")

    wiki.after_lookup = update
    if change == "error":
        with pytest.raises(ConnectionError):
            run()
    else:
        run()
    wiki.delete.assert_not_called()
    assert not wiki.saves


def test_revision_rechecked_after_redirect_resolution(wiki, monkeypatch):
    original = wiki.getredirtarget
    seen = []

    def resolve(page, **kwargs):
        target = original(page, **kwargs)
        seen.append(page)
        if len(seen) == 2:
            wiki.pages["A"] = (9, "救回的正文")
        return target

    monkeypatch.setattr(wiki, "getredirtarget", resolve)
    run()
    assert len(seen) == 2
    wiki.delete.assert_not_called()
    assert not wiki.saves


@pytest.mark.parametrize("text", ["正文", "#REDIRECT [[C]]"])
def test_live_targets_are_not_broken_redirects(wiki, text):
    wiki.pages["B"] = (2, text)
    run()
    wiki.delete.assert_not_called()
    assert not wiki.saves


def test_missing_delete_right_preserves_speedy_deletion_path(wiki, monkeypatch):
    monkeypatch.setattr(wiki, "has_right", lambda right: False)
    monkeypatch.setattr(
        redirect.RedirectRobot, "sdtemplate", property(lambda bot: "{{Speedy}}")
    )
    run()
    wiki.delete.assert_not_called()
    [(text, options)] = wiki.saves
    assert text == "{{Speedy}}\n" + wiki.pages["A"][1]
    assert options["baserevid"] == 1 and options["nocreate"] is True


@pytest.mark.parametrize("fragment", ["", "#章节"])
@pytest.mark.parametrize("hops", [1, 2, 3])
def test_double_redirect_uses_the_terminal_article(wiki, monkeypatch, fragment, hops):
    from pywikibot.site import APISite

    names = "ABCD"[: hops + 1]
    links = []
    for index, (src, dst) in enumerate(pairwise(names)):
        anchor = fragment if index == 0 else ""
        wiki.pages[src] = (index + 1, f"#REDIRECT [[{dst}{anchor}]]\n<!-- keep -->")
        links.append({"from": src, "to": dst, "tofragment": anchor.lstrip("#")})
    end = names[-1]
    wiki.pages[end] = (8, "正文")
    wiki.double_redirects = lambda: iter([pwb.Page(wiki, "A")])
    wiki.mediawiki_message = lambda key: "非目标"
    monkeypatch.setattr(pwb.Page, "properties", lambda *args, **kw: {})

    def request(*, titles, **kwargs):
        query = {
            "redirects": links[names.index(titles) :],
            "pages": {"8": {"pageid": 8, "title": end, "ns": 0, "lastrevid": 8}},
        }
        return SimpleNamespace(submit=lambda: {"query": query})

    wiki.simple_request = request
    wiki.getredirtarget = APISite.getredirtarget.__get__(wiki)
    cmd = build_cmd(next(j.cmd for j in jobs if j.name == "redirect-do"))
    with maintenance.capture() as batch:
        redirect.main(*cmd[3:])
    assert batch.completed and not batch.events
    wiki.delete.assert_not_called()
    if hops == 1:
        assert not wiki.saves
        return
    [(text, options)] = wiki.saves
    assert text == f"#REDIRECT [[{end}{fragment}]]\n<!-- keep -->"
    assert options["baserevid"] == 1 and options["nocreate"] is True


@pytest.mark.parametrize("target", ["A", "A#其他", "B", "X", "Template:T"])
def test_move_to_invalid_redirect_chain_is_not_a_repair_or_deletion(wiki, target):
    wiki.moves["B"] = "C"
    wiki.pages["C"] = (2, f"#REDIRECT [[{target}]]")
    wiki.pages["Template:T"] = (3, "模板")
    run()
    assert not wiki.saves
    wiki.delete.assert_not_called()


@pytest.mark.parametrize("via_move", [False, True])
def test_move_and_redirect_chain_reaches_live_article(wiki, via_move):
    wiki.moves["B"] = "C"
    wiki.pages["C"] = (2, "#REDIRECT [[X]]")
    if via_move:
        wiki.moves["X"] = "D"
    else:
        wiki.pages["X"] = (3, "#REDIRECT [[D]]")
    wiki.pages["D"] = (4, "正文")
    run()
    [(text, options)] = wiki.saves
    assert text == "#REDIRECT [[D#章节]]\n<!-- keep -->"
    assert not options["asynchronous"]
    wiki.delete.assert_not_called()


def test_double_redirect_cycle_keeps_origin_and_does_not_save(wiki, monkeypatch):
    wiki.pages["B"] = (2, "#REDIRECT [[A]]")
    wiki.double_redirects = lambda: iter([pwb.Page(wiki, "A")])
    wiki.mediawiki_message = lambda key: "非目标"
    monkeypatch.setattr(pwb.Page, "properties", lambda *a, **kw: {})
    with maintenance.capture() as batch:
        redirect.main("do", "-always")
    assert batch.completed and batch.events == [
        ("redirect", "A", "A", "CircularRedirectError")
    ]
    assert not wiki.saves
    wiki.delete.assert_not_called()


def test_double_redirect_source_changed_to_article(wiki):
    wiki.pages["A"] = (2, "救回的正文")
    wiki.double_redirects = lambda: iter([pwb.Page(wiki, "A")])
    redirect.main("do", "-always")
    assert not wiki.saves
    wiki.delete.assert_not_called()


def test_system_error_during_repair_propagates_without_delete(monkeypatch):
    site = Wiki()
    site.moves["B"] = "C"
    site.pages["C"] = (2, "正文")
    edit = Mock(side_effect=pwb.exceptions.ServerError("outage"))
    monkeypatch.setattr(site, "editpage", edit, raising=False)
    install_site(site, monkeypatch)
    # 原有异步路径不能用真实线程在夹具销毁后继续保存。
    queued = Mock()
    monkeypatch.setattr(pwb, "async_request", queued)
    with pytest.raises(pwb.exceptions.ServerError, match="outage"):
        run()
    queued.assert_not_called()
    edit.assert_called_once()
    site.delete.assert_not_called()
