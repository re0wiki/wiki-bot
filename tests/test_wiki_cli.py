"""用 pwb 的实际脚本装载器核对命令行；拦截站点创建、登录和最终写入。"""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from repo_loader import REPO_ROOT

import pywikibot as pwb
from pywikibot import config
from pywikibot.scripts import wrapper
from src.jobs.jobs import jobs
from src.jobs.run_job import build_cmd

SCRIPTS = [job.cmd[0] for job in jobs if job.cmd[0].startswith("re0_")]


@pytest.fixture
def invoke(monkeypatch):
    monkeypatch.setattr(pwb, "_sites", {})
    monkeypatch.setattr(config, "simulate", False)
    monkeypatch.setattr(config, "mylang", "zh")
    monkeypatch.setattr(config, "family", "re0")
    monkeypatch.setattr(config, "usernames", {"re0": {"zh": "IchiSanNi"}})
    monkeypatch.setattr(pwb.bot, "_user_override", None)
    monkeypatch.setattr(pwb.bot, "init_handlers", Mock())
    monkeypatch.setattr(pwb.bot, "writeToCommandLogFile", Mock())
    monkeypatch.setattr(
        pwb, "Site", Mock(side_effect=AssertionError("unexpected site"))
    )
    monkeypatch.setattr(sys, "path", sys.path.copy())

    def run(name, *args):
        path = REPO_ROOT / "src" / "scripts" / f"{name}.py"
        wrapper.run_python_file(str(path), list(args))

    return run


@pytest.mark.parametrize("name", SCRIPTS)
@pytest.mark.parametrize("option", ["--help", "-h", "-help"])
def test_script_help_never_initializes_site(invoke, name, option):
    with pytest.raises(SystemExit) as result:
        invoke(name, option)
    assert result.value.code == 0


@pytest.mark.parametrize("name", SCRIPTS)
@pytest.mark.parametrize("option", ["-simualte", "--oops", "-lang:de", "-user:Other"])
def test_reject_invalid_invocation_before_site(invoke, name, option):
    with pytest.raises(SystemExit) as result:
        invoke(name, option, "-always")
    assert result.value.code


def test_override_before_script_is_not_a_writable_target(invoke, monkeypatch):
    monkeypatch.setattr(config, "mylang", "de")
    with pytest.raises(SystemExit) as result:
        invoke("re0_transferbot", "-always")
    assert result.value.code


@pytest.mark.parametrize("option", ["-s", "--simulate", "-simulate"])
def test_quote_preview_skips_everything(invoke, monkeypatch, tmp_path, option):
    from src import nekoquote

    monkeypatch.setattr(nekoquote, "DATA", tmp_path / "data")
    invoke("re0_nekoquote", option)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("option", ["-s", "--simulate", "-simulate", "-always"])
def test_transfer_with_actionable_inputs(invoke, monkeypatch, option):
    from src import wiki_read

    en, zh = Mock(code="en"), Mock(code="zh")
    zh.family.name = "re0"
    zh.user.return_value = "IchiSanNi"
    zh.allpages.return_value = []
    en.allpages.return_value = [SimpleNamespace(title=lambda: "New")]
    monkeypatch.setattr(
        pwb, "Site", lambda lang="zh", *a, **kw: en if lang == "en" else zh
    )
    created = Mock(site=zh, namespace=lambda: 0)
    monkeypatch.setattr(pwb, "Page", Mock(return_value=created))

    def pages(site, titles, **kwargs):
        if not titles:
            return {}
        if site is zh:
            return {"New": {"title": "New", "ns": 0, "missing": True}}
        return {
            "New": {
                "ns": 0,
                "title": "New",
                "revisions": [{"revid": 1, "slots": {"main": {"content": "正文"}}}],
            }
        }

    monkeypatch.setattr(wiki_read, "query_pages", pages)
    invoke("re0_transferbot", option)
    if option == "-always":
        zh.login.assert_called_once()
        created.save.assert_called_once()
        assert created.save.call_args.kwargs["createonly"]
        assert "正文" in created.text
    else:
        created.save.assert_not_called()
        zh.login.assert_not_called()


@pytest.mark.parametrize("simulate", [False, True])
def test_jobs_with_generators_are_consumed(monkeypatch, invoke, simulate):
    from pywikibot.pagegenerators import GeneratorFactory
    from pywikibot.site import BaseSite, Namespace

    # 真实解析生成器参数并构建并集；在枚举开始前停下。
    class Parsed(Exception):
        pass

    observed = []
    combine = GeneratorFactory.getCombinedGenerator

    class Site(BaseSite):
        @staticmethod
        def _build_namespaces():
            return Namespace.builtin_namespaces() | {
                828: Namespace(828, "Module", case="first-letter")
            }

        def allpages(self, *, start, namespace, filterredir):
            assert start == "!" and filterredir is False
            observed.append(int(namespace))
            return iter(())

        def user(self):
            return "IchiSanNi"

        def login(self):
            assert not simulate

    def category(self, name, *, recurse, gen_func):
        assert recurse is True
        observed.append(name)
        return iter(())

    def stop(self, *args, **kwargs):
        assert combine(self, *args, **kwargs) is not None
        raise Parsed

    site = Site("zh", "re0")
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: site)
    monkeypatch.setattr(GeneratorFactory, "getCategoryGen", category)
    monkeypatch.setattr(GeneratorFactory, "getCombinedGenerator", stop)
    expected = {
        "gallery": ["图库"],
        "move": [0],
        "redirect": [0],
        "fixing-redirects": [0, 4, 10, 14, 828, 8],
    }
    for job in jobs:
        if job.name not in expected:
            continue
        script, *args = build_cmd(job.cmd, simulate)[2:]
        observed.clear()
        monkeypatch.setattr(config, "simulate", False)
        with pytest.raises(Parsed):
            invoke(script, *args)
        assert bool(config.simulate) is simulate
        assert observed == expected.pop(job.name)
    assert not expected


@pytest.mark.parametrize("lang, user", [("zh", "Other"), ("en", "IchiSanNi")])
def test_wrong_site_or_actual_login_stops_before_enumeration(
    invoke, monkeypatch, lang, user
):
    site = Mock(code=lang)
    site.family.name = "re0"
    site.user.return_value = user
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: site)
    with pytest.raises(RuntimeError, match="目标|账号"):
        invoke("re0_transferbot", "-always")
    site.allpages.assert_not_called()
    assert site.login.call_count == int(lang == "zh")
