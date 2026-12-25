"""工具入口不能依靠 pytest 的默认收集范围保护生产数据。"""

import runpy
import sys
from unittest.mock import Mock

import pytest
from repo_loader import REPO_ROOT, load_module

import pywikibot as pwb
from pywikibot import pagegenerators

TOOLS = [
    "src/tools/audit_wikipedia_links.py",
    "src/tools/dump_modules.py",
    "src/tools/recheck_template_usage.py",
    "src/tools/redlinks_audit.py",
    "src/tools/series_nav_audit.py",
    "src/tools/template_complexity.py",
    "src/tools/template_inventory.py",
    "src/nekoquote/bootstrap.py",
    "src/nekoquote/build.py",
    "src/nekoquote/chain.py",
    "src/nekoquote/deploy.py",
    "src/nekoquote/merge.py",
    "src/nekoquote/pull_wiki.py",
    "src/nekoquote/translate.py",
    "src/nekoquote/verify_rt.py",
    "src/tools/audit_langlinks.py",
    "src/tools/check_css_imports.py",
    "src/tools/scan_title_prefixes.py",
    "src/tools/test_pwb_throttle.py",
    "src/tools/verify_wiki_access.py",
    "src/nekoquote/epcalendar.py",
    "src/nekoquote/epmarks.py",
    *(
        p.relative_to(REPO_ROOT).as_posix()
        for p in sorted((REPO_ROOT / "src/oneoff").glob("*.py"))
    ),
]


@pytest.mark.parametrize("path", TOOLS)
def test_import_and_help_are_offline(monkeypatch, tmp_path, path):
    import requests

    from src import nekoquote

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(nekoquote, "DATA", tmp_path)
    monkeypatch.setattr(pwb, "Site", Mock(side_effect=AssertionError("site on import")))
    monkeypatch.setattr(
        requests, "Session", Mock(side_effect=AssertionError("HTTP on import"))
    )
    name = path.removesuffix(".py").replace("/", ".")
    monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setattr(sys, "argv", [path, "--help"])

    def invoke(run_name):
        if not path.startswith("src/nekoquote/"):
            runpy.run_path(str(REPO_ROOT / path), run_name=run_name)
        else:
            runpy.run_module(name, run_name=run_name)

    invoke("_offline_probe")
    with pytest.raises(SystemExit) as result:
        invoke("__main__")
    assert result.value.code == 0
    assert not list(tmp_path.iterdir())


def test_import_translation_never_reads_credentials(monkeypatch):
    from src.nekoquote import llm

    monkeypatch.setattr(
        llm, "get_config", lambda *a: pytest.fail("import 不得启动翻译或读取配置")
    )
    monkeypatch.delitem(sys.modules, "src.nekoquote.translate", raising=False)
    runpy.run_module("src.nekoquote.translate")


def test_sandbox_write_requires_apply(monkeypatch):
    site = Mock()
    site.user.return_value = "IchiSanNi"
    sandbox = Mock(text="旧")
    sandbox.latest_revision.revid = 123
    monkeypatch.setattr(pwb, "Site", Mock(return_value=site))
    monkeypatch.setattr(pwb, "Page", Mock(side_effect=[sandbox, Mock(text="回读不符")]))
    monkeypatch.setattr(pagegenerators, "PreloadingGenerator", lambda *a, **kw: [])
    tool = load_module("throttle", "src/tools/test_pwb_throttle.py")
    tool.main([])
    sandbox.save.assert_not_called()
    with pytest.raises(RuntimeError, match="回读"):
        tool.main(["--apply"])
    assert sandbox.save.call_args.kwargs["baserevid"] == 123
    assert sandbox.save.call_args.kwargs["nocreate"] is True


def test_no_unguarded_history_scripts():
    import ast

    for path in (REPO_ROOT / "src/oneoff").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(
                node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.ClassDef)
            ):
                continue
            if (
                isinstance(node, ast.If)
                and ast.unparse(node.test) == "__name__ == '__main__'"
            ):
                continue
            assert not any(isinstance(n, ast.Call) for n in ast.walk(node)), path
