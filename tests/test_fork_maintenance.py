"""常驻任务依赖的 fork 行为：断点、页面例外和逐页编辑摘要。"""

from copy import deepcopy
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
    ],
)
def test_fixes_skip_mediawiki_js_but_process_messages(monkeypatch, fix, text):
    bot = replace_bot(monkeypatch, fix, always=True)
    bot.treat(Mock(title=lambda **kw: "MediaWiki:Common.js", text=text))
    bot.userPut.assert_not_called()
    bot.treat(Mock(title=lambda **kw: "MediaWiki:Custom-nav-X/zh-hans", text=text))
    bot.userPut.assert_called_once()
