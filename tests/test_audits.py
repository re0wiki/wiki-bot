"""模块、红链、模板与 wikipedia 审计工具的离线回归测试（不触 wiki、不写仓库目录）。"""

from __future__ import annotations

import datetime
import json
import os
import re
import runpy
import sys
import types
from pathlib import Path

import pytest
from repo_loader import REPO_ROOT, load_module

import pywikibot
from pywikibot.data import api

# ── contract 共享接口替身 ─────────────────────────────────────


def _active_text(text: str) -> str:
    pat = re.compile(
        r"<!--.*?-->|<(nowiki|pre|source|syntaxhighlight)\b[^>]*>.*?</\1\s*>",
        re.DOTALL | re.IGNORECASE,
    )

    def mask(m: re.Match[str]) -> str:
        return "".join("\n" if ch == "\n" else " " for ch in m.group(0))

    return pat.sub(mask, text)


def _normalize(title: str) -> str:
    s = " ".join(title.strip().replace("_", " ").split())
    return s[:1].upper() + s[1:] if s else s


def _page_dict(title: str, text: str, categories: list[str] | None = None) -> dict:
    p: dict = {
        "title": title,
        "pageid": abs(hash(title)) % 100000,
        "revisions": [{"slots": {"main": {"content": text}}}],
    }
    if categories is not None:
        p["categories"] = [{"title": c} for c in categories]
    return p


@pytest.fixture(autouse=True)
def _restore_pythonpath(monkeypatch):
    # 旧版脚本在 import 时 pop PYTHONPATH；隔离该副作用，避免污染同进程其他测试
    monkeypatch.setenv("PYTHONPATH", os.environ.get("PYTHONPATH", ""))


@pytest.fixture(autouse=True)
def _fail_fast_pywikibot_io(monkeypatch):
    """默认禁止任何真实 pywikibot 站点/请求对象创建；各测试按需自行覆盖替身。"""

    def forbid(*a, **kw):
        raise AssertionError(f"测试未预期的 pywikibot IO: {a!r} {kw!r}")

    monkeypatch.setattr(pywikibot, "Site", forbid)
    monkeypatch.setattr(pywikibot, "Category", forbid)
    monkeypatch.setattr(api, "QueryGenerator", forbid)
    monkeypatch.setattr(api, "Request", forbid)


@pytest.fixture
def wiki_stubs(monkeypatch):
    """安装 contract 的 wiki_read / wiki_text 替身，返回可配置的命名空间数据源。"""

    state = {"fetch": lambda ns, filterredir, categories: {}}

    def fake_read_namespace(site, namespace, *, filterredir=None, categories=False):
        data = state["fetch"](namespace, filterredir, categories)
        out = {}
        for title, val in data.items():
            if isinstance(val, dict) and "revisions" in val:
                out[title] = val
            else:
                out[title] = _page_dict(
                    title, val, ["Category:API分类"] if categories else None
                )
        return out

    def fake_page_text(page):
        revs = page.get("revisions")
        if not revs:
            raise ValueError(f"missing revisions: {page.get('title')}")
        return revs[0]["slots"]["main"]["content"]

    wr = types.SimpleNamespace(
        read_namespace=fake_read_namespace,
        page_text=fake_page_text,
        query_pages=lambda site, titles, **kw: {},
    )
    wt = types.SimpleNamespace(
        active_text=_active_text,
        normalize=_normalize,
        en_title=lambda text: None,
    )

    import src

    monkeypatch.setitem(sys.modules, "src.wiki_read", wr)
    monkeypatch.setitem(sys.modules, "src.wiki_text", wt)
    monkeypatch.setattr(src, "wiki_read", wr, raising=False)
    monkeypatch.setattr(src, "wiki_text", wt, raising=False)

    def set_pages(pages_by_ns: dict[int, dict]):
        state["fetch"] = lambda ns, filterredir, categories: pages_by_ns.get(ns, {})

    state["set_pages"] = set_pages
    state["state"] = state
    return state


@pytest.fixture
def safe_env(tmp_path, monkeypatch):
    """在 tmp_path 中运行，禁止加载阶段意外创建真 Site 或触发网络。"""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        pywikibot,
        "Site",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("import 阶段不得创建 Site")
        ),
    )
    monkeypatch.setattr(
        api,
        "QueryGenerator",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("import 阶段不得创建 QueryGenerator")
        ),
    )
    monkeypatch.setattr(
        api,
        "Request",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("import 阶段不得创建 api.Request")
        ),
    )
    return tmp_path


def _forbid_site(monkeypatch):
    monkeypatch.setattr(
        pywikibot,
        "Site",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("import 阶段不得调用 pywikibot.Site")
        ),
    )


def load_tool(name: str):
    return load_module(name, f"src/tools/{name}.py")


# ── import 安全与直接脚本兼容 ──────────────────────────────────

ALL_TOOLS = (
    "dump_modules",
    "redlinks_audit",
    "recheck_template_usage",
    "template_inventory",
    "audit_wikipedia_links",
    "template_complexity",
)


@pytest.mark.parametrize("name", ALL_TOOLS)
def test_import_is_side_effect_free(name, safe_env, monkeypatch, wiki_stubs):
    # Site 在 import 时被调用即失败（fixture safe_env 已设置抛错替身）
    mod = load_tool(name)
    assert mod is not None
    # 运行目录下不得产生任何快照或报告文件
    assert not (safe_env / "logs").exists()
    # runpy 默认非 __main__ 名称执行也不得产生副作用
    runpy.run_path(str(REPO_ROOT / "src" / "tools" / f"{name}.py"))
    assert not (safe_env / "logs").exists()


def test_all_tools_run_as_main_script(tmp_path, monkeypatch, wiki_stubs):
    """以 run_name='__main__' 直接执行六个脚本，验证直接脚本入口与默认 logs/ 路径。"""
    monkeypatch.chdir(tmp_path)
    wiki_stubs["set_pages"](
        {10: {"Template:T": "x"}, 0: {}, 828: {"Module:M": "return 1"}}
    )

    class EmptySite:
        def simple_request(self, **params):
            def submit():
                if params.get("meta") == "siteinfo":
                    return {"query": {"statistics": {"articles": 0}}}
                return {"query": {"allpages": []}}

            return type("R", (), {"submit": staticmethod(submit)})()

    class FakeCat:
        def __init__(self, site, title):
            pass

        def members(self):
            return iter(())

    monkeypatch.setattr(pywikibot, "Site", lambda *a, **kw: EmptySite())
    monkeypatch.setattr(pywikibot, "Category", FakeCat)

    for name in ALL_TOOLS:
        monkeypatch.setattr(sys, "argv", [name])
        runpy.run_path(
            str(REPO_ROOT / "src" / "tools" / f"{name}.py"), run_name="__main__"
        )

    assert (tmp_path / "logs" / "modules" / "manifest.json").is_file()
    assert (tmp_path / "logs" / "redlinks_audit.json").is_file()
    assert list((tmp_path / "logs").glob("template_usage_recheck_*.json"))
    assert (tmp_path / "logs" / "template_inventory.json").is_file()
    assert (tmp_path / "logs" / "template_complexity.json").is_file()


# ── dump_modules ─────────────────────────────────────────────


def _is_windows_safe_lua_name(fname: str) -> bool:
    if not fname.endswith(".lua"):
        return False
    if any(c in fname for c in '<>:"/\\|?*') or any(ord(c) < 32 for c in fname):
        return False
    if fname != fname.rstrip(". "):
        return False
    reserved = {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    first = fname[:-4].split(".")[0].upper()
    return first not in reserved


def test_dump_modules_filenames_manifest_and_new_dir(tmp_path, monkeypatch, wiki_stubs):
    wiki_stubs["set_pages"](
        {
            828: {
                "Module:Utils": "return 1",
                "Module:Foo/bar": "return 'sub'",
                "Module:Foo__bar": "return 'literal'",
                "Module:FooBar": "return 'camel'",
                "Module:Foobar": "return 'flat'",
                "Module:CON": "return 'con'",
                "Module:con.lua": "return 'con2'",
                "Module:Bad?name*<x>": "return 'unsafe'",
                "Module:Trail.": "return 'dot'",
                "Module:Init/doc": "-- doc",
            }
        }
    )
    mod = load_tool("dump_modules")

    outdir = tmp_path / "snap"
    (outdir / "new" / "nested").mkdir(parents=True)
    (outdir / "new" / "Init.lua").write_text("STAGED NEW", encoding="utf-8")
    (outdir / "new" / "nested" / "keep.txt").write_text("KEEP", encoding="utf-8")
    (outdir / "StaleDeleted.lua").write_text("STALE", encoding="utf-8")

    fake_site = object()
    manifest = mod.main(outdir=outdir, site=fake_site)

    lua_files = [p.name for p in outdir.iterdir() if p.is_file() and p.suffix == ".lua"]
    assert all(_is_windows_safe_lua_name(f) for f in lua_files)
    assert len({f.casefold() for f in lua_files}) == len(lua_files)
    # 去尾点/空格后也互不冲突
    assert len({f.rstrip(". ").casefold() for f in lua_files}) == len(lua_files)

    # 常规模块保持原有 <Name>.lua 命名，消费者脚本可直接读取
    assert (outdir / "Utils.lua").read_text(encoding="utf-8") == "return 1"

    # 清单把每个非 doc 模块映射到实际落盘文件，内容逐一对应
    mapping = manifest["modules"]
    assert mapping["Utils"] == "Utils.lua"
    on_disk = json.loads((outdir / "manifest.json").read_text(encoding="utf-8"))
    assert on_disk["modules"] == mapping
    for title in (
        "Utils",
        "Foo/bar",
        "Foo__bar",
        "FooBar",
        "Foobar",
        "CON",
        "con.lua",
        "Bad?name*<x>",
        "Trail.",
    ):
        assert title in mapping, f"manifest 缺少模块 {title}"
        fpath = outdir / mapping[title]
        assert fpath.is_file(), f"{mapping[title]} 不存在"
        assert fpath.read_text(encoding="utf-8") in {
            t
            for t in [
                "return 1",
                "return 'sub'",
                "return 'literal'",
                "return 'camel'",
                "return 'flat'",
                "return 'con'",
                "return 'con2'",
                "return 'unsafe'",
                "return 'dot'",
            ]
        }

    # 标题集合与写入文件内容严格一一对应（无碰撞互相覆盖）
    texts = {(outdir / mapping[t]).read_text(encoding="utf-8") for t in mapping}
    assert len(texts) == len(mapping) == 9
    assert "Init" not in mapping
    assert not any("doc" in f.casefold() for f in lua_files)

    # logs/modules/new 完全保留，过期快照清理
    assert (outdir / "new" / "Init.lua").read_text(encoding="utf-8") == "STAGED NEW"
    assert (outdir / "new" / "nested" / "keep.txt").read_text(
        encoding="utf-8"
    ) == "KEEP"
    assert not (outdir / "StaleDeleted.lua").exists()
    assert (outdir / "manifest.json").is_file()


def test_dump_modules_fetch_failure_preserves_old_snapshot(
    tmp_path, monkeypatch, wiki_stubs
):
    mod = load_tool("dump_modules")
    outdir = tmp_path / "snap"
    outdir.mkdir()
    (outdir / "Keep.lua").write_text("GOOD", encoding="utf-8")
    (outdir / "manifest.json").write_text('{"old": 1}', encoding="utf-8")

    def boom(ns, filterredir, categories):
        raise ValueError("缺正文")

    wiki_stubs["state"]["fetch"] = boom
    with pytest.raises(ValueError):
        mod.main(outdir=outdir, site=object())

    assert (outdir / "Keep.lua").read_text(encoding="utf-8") == "GOOD"
    assert (outdir / "manifest.json").read_text(encoding="utf-8") == '{"old": 1}'


@pytest.mark.parametrize("exc_factory", [OSError, KeyboardInterrupt])
def test_dump_modules_manifest_commit_failure_keeps_old_manifest_targets(
    tmp_path, monkeypatch, wiki_stubs, exc_factory
):
    import src.atomic_json

    mod = load_tool("dump_modules")
    outdir = tmp_path / "snap"
    wiki_stubs["set_pages"](
        {828: {"Module:A": "A-OLD", "Module:B": "B-OLD", "Module:A/doc": "doc"}}
    )
    first = mod.main(outdir=outdir, site=object())
    manifest_before = (outdir / "manifest.json").read_bytes()
    (outdir / "new").mkdir()
    (outdir / "new" / "keep.lua").write_text("STAGED", encoding="utf-8")
    (outdir / "notes.txt").write_text("KEEP", encoding="utf-8")
    sub = outdir / "sub"
    sub.mkdir()
    (sub / "keep.lua").write_text("SUBKEEP", encoding="utf-8")

    wiki_stubs["set_pages"]({828: {"Module:A": "A-NEW", "Module:C": "C-NEW"}})
    real_write_json = src.atomic_json.write_json

    def fail_manifest(path, *args, **kwargs):
        if Path(path).name == "manifest.json":
            # 即使进程在清单提交前被强杀，旧索引也必须仍能读出完整旧批次。
            assert (outdir / "A.lua").read_text(encoding="utf-8") == "A-OLD"
            assert (outdir / "B.lua").read_text(encoding="utf-8") == "B-OLD"
            raise exc_factory("manifest commit interrupted")
        return real_write_json(path, *args, **kwargs)

    monkeypatch.setattr(src.atomic_json, "write_json", fail_manifest)

    with pytest.raises(exc_factory):
        mod.main(outdir=outdir, site=object())

    # 旧清单原封不动，且清单引用的文件仍是旧内容、未被删或混批
    assert (outdir / "manifest.json").read_bytes() == manifest_before
    assert first["modules"] == {"A": "A.lua", "B": "B.lua"}
    assert (outdir / first["modules"]["A"]).read_text(encoding="utf-8") == "A-OLD"
    assert (outdir / first["modules"]["B"]).read_text(encoding="utf-8") == "B-OLD"
    top_lua = {p.name for p in outdir.iterdir() if p.is_file() and p.suffix == ".lua"}
    assert top_lua == {"A.lua", "B.lua"}

    # new/、非 .lua 文件和子目录内文件均不受影响
    assert (outdir / "new" / "keep.lua").read_text(encoding="utf-8") == "STAGED"
    assert (outdir / "notes.txt").read_text(encoding="utf-8") == "KEEP"
    assert (sub / "keep.lua").read_text(encoding="utf-8") == "SUBKEEP"

    # 恢复后重跑可正常提交完整新快照并清理过期 B.lua
    monkeypatch.setattr(src.atomic_json, "write_json", real_write_json)
    second = mod.main(outdir=outdir, site=object())
    assert (outdir / second["modules"]["A"]).read_text(encoding="utf-8") == "A-NEW"
    assert (outdir / second["modules"]["C"]).read_text(encoding="utf-8") == "C-NEW"
    assert "B" not in second["modules"]
    assert not (outdir / "B.lua").exists()
    assert mod.main(outdir=outdir, site=object()) == second
    assert (outdir / "new" / "keep.lua").read_text(encoding="utf-8") == "STAGED"


def test_committed_snapshot_survives_stale_file_lock(
    tmp_path, monkeypatch, wiki_stubs, capsys
):
    mod = load_tool("dump_modules")
    wiki_stubs["set_pages"]({828: {"Module:A": "old", "Module:B": "B"}})
    first = mod.main(tmp_path, site=object())
    stale = tmp_path / first["modules"]["B"]
    wiki_stubs["set_pages"]({828: {"Module:A": "new"}})
    original = Path.unlink

    def locked(path, *args, **kwargs):
        if path == stale:
            raise PermissionError("locked")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", locked)
        current = mod.main(tmp_path, site=object())
    assert stale.exists() and "B.lua" in capsys.readouterr().err
    assert (tmp_path / current["modules"]["A"]).read_text(encoding="utf-8") == "new"
    assert json.loads((tmp_path / "manifest.json").read_bytes()) == current
    assert mod.main(tmp_path, site=object()) == current and not stale.exists()


def test_dump_modules_partial_lua_failure_rolls_back_live_files(
    tmp_path, monkeypatch, wiki_stubs
):
    import os

    mod = load_tool("dump_modules")
    outdir = tmp_path / "snap"
    wiki_stubs["set_pages"]({828: {"Module:A": "A-OLD", "Module:B": "B-OLD"}})
    mod.main(outdir=outdir, site=object())
    manifest_before = (outdir / "manifest.json").read_bytes()

    wiki_stubs["set_pages"]({828: {"Module:A": "A-NEW", "Module:B": "B-NEW"}})
    real_replace = os.replace
    seen = []

    def flaky_replace(src, dst):
        # A 已另存，B 写入失败时不得改变旧批次。
        if Path(dst).parent == outdir and Path(dst).name.startswith("B-"):
            seen.append(Path(dst))
            raise OSError("simulated replace failure")
        return real_replace(src, dst)

    monkeypatch.setattr(mod.os, "replace", flaky_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        mod.main(outdir=outdir, site=object())

    assert seen  # 确认故障注入确实触发过写入尝试
    assert (outdir / "manifest.json").read_bytes() == manifest_before
    assert (outdir / "A.lua").read_text(encoding="utf-8") == "A-OLD"
    assert (outdir / "B.lua").read_text(encoding="utf-8") == "B-OLD"
    top_lua = {p.name for p in outdir.iterdir() if p.is_file() and p.suffix == ".lua"}
    assert top_lua == {"A.lua", "B.lua"}


# ── redlinks_audit ───────────────────────────────────────────

rl = load_module("redlinks_audit", "src/tools/redlinks_audit.py")


def test_red_targets_exact_class_and_own_title_attr():
    html = """
    <span class="new" title="Foo（页面不存在）">a</span>
    <a class="newcategory" title="Category:Cat（页面不存在）">b</a>
    <span class="mw x new y" title="Multi（页面不存在）">c</span>
    <span class="newish" title="No1（页面不存在）">1</span>
    <span class="new-category" title="No2（页面不存在）">2</span>
    <span class="renew" title="No3（页面不存在）">3</span>
    <span class="notnewcategory" title="No4（页面不存在）">4</span>
    <span data-class="new" title="No5（页面不存在）">5</span>
    <span class="new" data-title="Wrong" title="Right（页面不存在）">6</span>
    <span class="new" data-title="OnlyData（页面不存在）">7</span>
    <span title="Order（页面不存在）" class="new">8</span>
    <span class="new" title='Single（页面不存在）'>9</span>
    <span class="new" title="A &amp; B（页面不存在）">10</span>
    <div class="new" title="DivTag（页面不存在）">11</div>
    """
    assert rl.red_targets(html) == {
        "Foo",
        "Category:Cat",
        "Multi",
        "Right",
        "Order",
        "Single",
        "A & B",
    }


class _FakeReq:
    def __init__(self, fn):
        self._fn = fn

    def submit(self):
        return self._fn()


def test_redlinks_rejects_repeated_cursor():
    data = {"query": {"allpages": []}, "continue": {"apcontinue": "x"}}
    pages = iter((data, data))
    site = types.SimpleNamespace(
        simple_request=lambda **kw: _FakeReq(
            lambda: next(pages, {"query": {"allpages": []}})
        )
    )
    with pytest.raises(ValueError, match="游标"):
        rl.ns_titles(site)


@pytest.mark.parametrize("bad_html", [None, {"unexpected": "bad"}, []])
def test_redlinks_invalid_html_is_not_an_empty_result(bad_html):
    with pytest.raises(TypeError):
        rl._html_text(bad_html)


def test_redlinks_partial_failure_keeps_good_and_saves_partial(tmp_path, monkeypatch):
    out_json = tmp_path / "logs" / "redlinks_audit.json"
    out_md = tmp_path / "logs" / "redlinks_audit.md"
    out_json.parent.mkdir(parents=True)
    out_json.write_text('{"good": true}', encoding="utf-8")
    out_md.write_text("GOOD MD", encoding="utf-8")

    monkeypatch.setattr(rl, "OUT_JSON", str(out_json))
    monkeypatch.setattr(rl, "OUT_MD", str(out_md))

    class PartialSite:
        def simple_request(self, **params):
            if params.get("list") == "allpages":
                ns = params["apnamespace"]
                titles = ["PageA", "PageB"] if ns == "0" else []
                return _FakeReq(
                    lambda: {"query": {"allpages": [{"title": t} for t in titles]}}
                )
            if params.get("action") == "parse":
                page = params["page"]

                def do(page=page):
                    if page == "PageB":
                        raise RuntimeError("parse timeout")
                    return {
                        "parse": {
                            "text": '<span class="new" title="TargetX（页面不存在）">x</span>',
                            "categorieshtml": "",
                        }
                    }

                return _FakeReq(do)
            raise AssertionError(f"unexpected request {params}")

    monkeypatch.setattr(rl.pywikibot, "Site", lambda *a, **kw: PartialSite())

    with pytest.raises(SystemExit) as exc:
        rl.main()
    assert exc.value.code

    # 好的正式报告不被部分失败结果覆盖
    assert out_json.read_text(encoding="utf-8") == '{"good": true}'
    assert out_md.read_text(encoding="utf-8") == "GOOD MD"

    # 部分结果另存到独立文件供诊断
    partial_json = tmp_path / "logs" / "redlinks_audit.partial.json"
    partial_md = tmp_path / "logs" / "redlinks_audit.partial.md"
    assert partial_json.is_file()
    assert partial_md.is_file()
    data = json.loads(partial_json.read_text(encoding="utf-8"))
    assert data["pages_failed"]
    assert data["pages_scanned"] == 1
    assert data["pages_attempted"] == 2
    assert "PageB" in partial_md.read_text(encoding="utf-8")
    assert data["body_redlinks"] == {"TargetX": ["PageA"]}


def test_redlinks_full_success_overwrites_and_clears_partial(tmp_path, monkeypatch):
    out_json = tmp_path / "redlinks_audit.json"
    out_md = tmp_path / "redlinks_audit.md"
    partial_json = tmp_path / "redlinks_audit.partial.json"
    partial_json.write_text("STALE PARTIAL", encoding="utf-8")
    monkeypatch.setattr(rl, "OUT_JSON", str(out_json))
    monkeypatch.setattr(rl, "OUT_MD", str(out_md))

    class OkSite:
        def simple_request(self, **params):
            if params.get("list") == "allpages":
                return _FakeReq(lambda: {"query": {"allpages": []}})
            raise AssertionError(params)

    monkeypatch.setattr(rl.pywikibot, "Site", lambda *a, **kw: OkSite())
    rl.main()
    assert json.loads(out_json.read_text(encoding="utf-8"))["pages_scanned"] == 0
    assert not partial_json.exists()


@pytest.mark.parametrize(
    "exc_kind", ["builtin_conn", "req_conn", "ssl", "read_timeout"]
)
def test_redlinks_transport_error_saves_partial_and_keeps_formal_report(
    tmp_path, monkeypatch, exc_kind
):
    import requests.exceptions as rex

    errors = {
        "builtin_conn": lambda: ConnectionError("connection reset"),
        "req_conn": lambda: rex.ConnectionError("requests conn"),
        "ssl": lambda: rex.SSLError("ssl handshake failed"),
        "read_timeout": lambda: rex.ReadTimeout("read timed out"),
    }
    exc_factory = errors[exc_kind]

    out_json = tmp_path / "logs" / "redlinks_audit.json"
    out_md = tmp_path / "logs" / "redlinks_audit.md"
    out_json.parent.mkdir(parents=True)
    out_json.write_text('{"good": true}', encoding="utf-8")
    out_md.write_text("GOOD MD", encoding="utf-8")
    monkeypatch.setattr(rl, "OUT_JSON", str(out_json))
    monkeypatch.setattr(rl, "OUT_MD", str(out_md))

    class NetFailSite:
        def simple_request(self, **params):
            if params.get("list") == "allpages":
                ns = params["apnamespace"]
                titles = ["PageA", "PageB", "PageC"] if ns == "0" else []
                return _FakeReq(
                    lambda: {"query": {"allpages": [{"title": t} for t in titles]}}
                )
            if params.get("action") == "parse":
                page = params["page"]

                def do(page=page):
                    if page == "PageB":
                        raise exc_factory()
                    return {
                        "parse": {
                            "text": f'<span class="new" title="Target_{page}（页面不存在）">x</span>',
                            "categorieshtml": "",
                        }
                    }

                return _FakeReq(do)
            raise AssertionError(f"unexpected request {params}")

    monkeypatch.setattr(rl.pywikibot, "Site", lambda *a, **kw: NetFailSite())

    with pytest.raises(SystemExit) as exc:
        rl.main()
    assert exc.value.code == 1

    assert out_json.read_text(encoding="utf-8") == '{"good": true}'
    assert out_md.read_text(encoding="utf-8") == "GOOD MD"

    partial_json = tmp_path / "logs" / "redlinks_audit.partial.json"
    partial_md = tmp_path / "logs" / "redlinks_audit.partial.md"
    data = json.loads(partial_json.read_text(encoding="utf-8"))
    assert data["pages_attempted"] == 3
    assert data["pages_scanned"] == 2
    assert len(data["pages_failed"]) == 1
    assert "PageB" in data["pages_failed"][0]
    assert data["body_redlinks"] == {
        "Target_PageA": ["PageA"],
        "Target_PageC": ["PageC"],
    }
    assert "PageB" in partial_md.read_text(encoding="utf-8")


@pytest.mark.parametrize("code_exc", [AttributeError, IndexError])
def test_redlinks_code_bug_is_not_swallowed_as_page_failure(
    tmp_path, monkeypatch, code_exc
):
    out_json = tmp_path / "redlinks_audit.json"
    out_md = tmp_path / "redlinks_audit.md"
    out_json.write_text('{"good": true}', encoding="utf-8")
    out_md.write_text("GOOD MD", encoding="utf-8")
    monkeypatch.setattr(rl, "OUT_JSON", str(out_json))
    monkeypatch.setattr(rl, "OUT_MD", str(out_md))

    class BugSite:
        def simple_request(self, **params):
            if params.get("list") == "allpages":
                ns = params["apnamespace"]
                titles = ["PageA"] if ns == "0" else []
                return _FakeReq(
                    lambda: {"query": {"allpages": [{"title": t} for t in titles]}}
                )
            return _FakeReq(lambda: (_ for _ in ()).throw(code_exc("code bug")))

    monkeypatch.setattr(rl.pywikibot, "Site", lambda *a, **kw: BugSite())

    with pytest.raises(code_exc, match="code bug"):
        rl.main()
    assert out_json.read_text(encoding="utf-8") == '{"good": true}'
    assert out_md.read_text(encoding="utf-8") == "GOOD MD"
    assert not (tmp_path / "redlinks_audit.partial.json").exists()


# ── recheck_template_usage ───────────────────────────────────


def test_usage_rejects_incomplete_template():
    pat = load_tool("recheck_template_usage").usage_pattern("Foo")
    assert pat.search("{{Foo}}") and pat.search("{{Foo|x}}")
    assert not pat.search("{{Foo}")


def test_recheck_usage_candidates_subpages_doc_split_and_matching(
    tmp_path, monkeypatch, wiki_stubs
):
    pages_by_ns = {
        10: {
            "Template:Alpha": "body",
            "Template:Beta": "body",
            "Template:Alpha/doc": "{{Alpha}} 自身示例",
            "Template:Beta/doc": "示例 {{Beta|x}}",
            "Template:Other/doc": "参见 {{Beta|示例}} 的说明",
            "Template:T/piece": "piece",
            "Template:TabSelf": "self",
            "Template:TabSelf/Part": "{{TabSelf}}",
            "Template:SubOnly": "s",
            "Template:Foo/Sub": "{{SubOnly}}",
        },
        0: {
            "角色:A": (
                "{{Alpha}} {{Template:Alpha|a=1}} {{subst:alpha}}\n"
                "<!-- {{Beta}} --> {{{Alpha|x}}} {{Alpha2}}\n"
            ),
            "角色:B": "<nowiki>{{Beta}}</nowiki><pre>{{Alpha}}</pre>",
            "角色:C": "{{T/piece|x=1}}",
            "角色:E": "{{Foo_bar}} {{Template : Alpha}}",
            "角色:TripleOnly": "{{{Alpha|默认}}}",
            "角色:CommentOnly": "<!-- {{Alpha}} -->",
        },
    }
    wiki_stubs["set_pages"](pages_by_ns)
    mod = load_tool("recheck_template_usage")

    mod.main(out_dir=tmp_path / "logs", site=object())

    # 保持既有 JSON 结构：dict[模板短名, list[非 doc 引用页标题]]
    saved = json.loads(
        next((tmp_path / "logs").glob("template_usage_recheck_*.json")).read_text(
            encoding="utf-8"
        )
    )
    assert isinstance(saved, dict) and all(isinstance(v, list) for v in saved.values())

    # 功能子页保留为候选
    assert "T/piece" in saved and "TabSelf/Part" in saved
    # /doc 子页不作为待删模板候选
    assert "Alpha/doc" not in saved and "Beta/doc" not in saved

    # Alpha 的非 doc 引用含 {{Template:Alpha}}、subst 与首字母大小写差异，不含注释/三花括号
    assert set(saved["Alpha"]) == {"角色:A", "角色:E"}
    assert "角色:TripleOnly" not in saved["Alpha"]
    assert "角色:CommentOnly" not in saved["Alpha"]
    # Beta 只出现在注释、nowiki、/doc 页面 -> 非 doc 引用为空
    assert saved["Beta"] == []
    # 功能子页作为调用方保留，不因属于 Template:{t}/* 前缀被排除
    assert saved["TabSelf"] == ["Template:TabSelf/Part"]
    assert saved["SubOnly"] == ["Template:Foo/Sub"]
    assert saved["T/piece"] == ["角色:C"]

    # 分出「仅 doc 引用」清单
    doc_files = list((tmp_path / "logs").glob("template_usage_doc_only_*.json"))
    assert len(doc_files) == 1
    doc_only = json.loads(doc_files[0].read_text(encoding="utf-8"))
    assert doc_only.get("Beta") == ["Template:Other/doc"]
    assert "Alpha" not in doc_only


def test_recheck_usage_failure_preserves_existing_report(
    tmp_path, monkeypatch, wiki_stubs
):
    mod = load_tool("recheck_template_usage")
    out_dir = tmp_path / "logs"
    out_dir.mkdir()
    today = datetime.datetime.now(tz=datetime.UTC).date()
    existing = out_dir / f"template_usage_recheck_{today:%Y-%m-%d}.json"
    existing.write_text('{"Alpha": ["Keep"]}', encoding="utf-8")

    def boom(ns, filterredir, categories):
        if ns == 4:
            raise ValueError("分页截断")
        return {}

    wiki_stubs["state"]["fetch"] = boom
    with pytest.raises(ValueError):
        mod.main(out_dir=out_dir, site=object())
    assert json.loads(existing.read_text(encoding="utf-8")) == {"Alpha": ["Keep"]}


# ── template_inventory ───────────────────────────────────────


def test_inventory_onlyinclude_noinclude_and_category_aliases(
    tmp_path, monkeypatch, wiki_stubs
):
    wiki_stubs["set_pages"](
        {
            10: {
                "Template:OnlyWrap": (
                    "<onlyinclude>正文</onlyinclude>"
                    "<noinclude>[[Category:自身分类]]</noinclude>"
                    "[[分类:外部不泄漏]]"
                ),
                "Template:OnlyLeak": (
                    "<onlyinclude>[[分類:内泄]]</onlyinclude><noinclude>[[Category:不泄]]</noinclude>"
                ),
                "Template:NoOnly": (
                    "[[分類:體]]<noinclude>[[Category:文檔類]]</noinclude>"
                    "[[:Category:導航連結]]<!-- [[Category:註釋類]] -->"
                ),
            }
        }
    )

    class FakeCat:
        def __init__(self, site, title):
            self.title = title

        def members(self):
            return iter(())

    monkeypatch.setattr(pywikibot, "Category", FakeCat)
    mod = load_tool("template_inventory")
    result = mod.main(site=object(), out_path=tmp_path / "inv.json")
    inv = result["inventory"]

    assert inv["Template:OnlyWrap"]["cats_leaked_outside_noinclude"] == []
    assert set(inv["Template:OnlyWrap"]["cats_in_wikitext"]) == {
        "自身分类",
        "外部不泄漏",
    }

    assert inv["Template:OnlyLeak"]["cats_leaked_outside_noinclude"] == ["内泄"]

    assert inv["Template:NoOnly"]["cats_leaked_outside_noinclude"] == ["體"]
    assert set(inv["Template:NoOnly"]["cats_in_wikitext"]) == {"體", "文檔類"}


def test_inventory_doc_content_shared_doc_and_active_call(
    tmp_path, monkeypatch, wiki_stubs
):
    wiki_stubs["set_pages"](
        {
            10: {
                "Template:WithContent": "{{Documentation|content=<nowiki>{{X}}</nowiki>說明|lang=zh}}",
                "Template:TripleDoc": "{{Documentation|content={{{1|默认说明}}}}}",
                "Template:EmptyContent": "{{Documentation|content=   |lang=zh}}",
                "Template:Shared": "{{Documentation|Quote/doc}}",
                "Template:Quote/doc": ";Quote 文档",
                "Template:MissingShared": "{{Documentation|1=NotExist/doc}}",
                "Template:HasOwnDoc": "{{Documentation}}\n",
                "Template:HasOwnDoc/doc": "文档",
                "Template:CommentOnly": "<!-- {{Documentation}} --> <nowiki>{{Documentation}}</nowiki>",
                "Template:Foo": "<onlyinclude>[[Category:模板]]</onlyinclude>",
            }
        }
    )

    class FakeCat:
        def __init__(self, site, title):
            self.title = title

        def members(self):
            return iter(())

    monkeypatch.setattr(pywikibot, "Category", FakeCat)
    mod = load_tool("template_inventory")
    result = mod.main(site=object(), out_path=tmp_path / "inv.json")
    inv = result["inventory"]

    assert inv["Template:WithContent"]["doc_via_content_param"] is True
    assert inv["Template:TripleDoc"]["doc_via_content_param"] is True
    assert inv["Template:EmptyContent"]["doc_via_content_param"] is False

    assert inv["Template:Shared"]["has_shared_doc"] is True
    assert inv["Template:MissingShared"]["has_shared_doc"] is False

    assert inv["Template:HasOwnDoc"]["has_doc_subpage"] is True
    assert inv["Template:CommentOnly"]["uses_Documentation_tpl"] is False
    assert inv["Template:Shared"]["has_any_doc"] is True
    assert inv["Template:EmptyContent"]["has_any_doc"] is False


def test_inventory_summary_counts_shared_doc(tmp_path, monkeypatch, wiki_stubs, capsys):
    wiki_stubs["set_pages"](
        {
            10: {
                "Template:Shared": "{{Documentation|Quote/doc}}",
                "Template:Quote/doc": "doc",
                "Template:EmptyContent": "{{Documentation|content= |lang=zh}}",
            }
        }
    )

    class FakeCat:
        def __init__(self, site, title):
            pass

        def members(self):
            return iter(())

    monkeypatch.setattr(pywikibot, "Category", FakeCat)
    mod = load_tool("template_inventory")
    mod.main(site=object(), out_path=tmp_path / "inv.json")
    out = capsys.readouterr().out
    # 顶层模板只有 Shared 与 EmptyContent 两个：Shared 有共享文档，缺任何文档应为 1
    m = re.search(r"缺任何文档\s*:\s*(\d+)", out)
    assert m and m.group(1) == "1"
    if "空调 Documentation" in out:
        phantom_line = out.split("空调 Documentation")[1].splitlines()[0]
        assert "Template:Shared" not in phantom_line
        assert "Template:EmptyContent" in phantom_line


def test_inventory_category_members_no_silent_truncation(
    tmp_path, monkeypatch, wiki_stubs
):
    wiki_stubs["set_pages"]({10: {"Template:T": "x"}})
    seen_calls = []

    class Member:
        def __init__(self, title, ns):
            self._title = title
            self._ns = ns

        def namespace(self):
            return self._ns

        def title(self):
            return self._title

    class BigCat:
        def __init__(self, site, title):
            self.title = title

        def members(self, *args, **kwargs):
            seen_calls.append((args, kwargs))
            assert not args and kwargs.get("total") is None, "不得带 total 上限截断"
            for i in range(2050):
                yield Member(f"Template:M{i}", 10)
            for i in range(3):
                yield Member(f"Category:Sub{i}", 14)

    monkeypatch.setattr(pywikibot, "Category", BigCat)
    mod = load_tool("template_inventory")
    result = mod.main(site=object(), out_path=tmp_path / "inv.json")
    assert len(result["category_模板"]["members"]) == 2050
    assert len(result["category_模板"]["subcats"]) == 3


def test_inventory_failure_preserves_existing_report(tmp_path, monkeypatch, wiki_stubs):
    mod = load_tool("template_inventory")
    out = tmp_path / "inv.json"
    out.write_text('{"old": 1}', encoding="utf-8")
    wiki_stubs["state"]["fetch"] = lambda *a: (_ for _ in ()).throw(ValueError("缺页"))
    with pytest.raises(ValueError):
        mod.main(site=object(), out_path=out)
    assert out.read_text(encoding="utf-8") == '{"old": 1}'


# ── template_complexity ──────────────────────────────────────


def test_complexity_scope_and_metrics(tmp_path, monkeypatch, wiki_stubs):
    wiki_stubs["set_pages"](
        {
            10: {
                "Template:RealRedir": "#重定向 [[Template:Target]]",
                "Template:Target": "{{#if:x|a|b}}",
                "Template:Target/doc": "{{#if:a|b}} 文档",
                "Template:Func/part": "{{#switch:x|a={{Inner}}|b=y}}",
                "Template:Noisy": (
                    "<!-- {{#if:a|b}} {{{p}}} --> <nowiki>{{#invoke:M}}</nowiki>"
                    "{{{param|}}}{{Outer|{{Inner}}}}"
                    "<noinclude>{{#expr:1+2}}{{DocA}}{{DocB}}</noinclude>"
                ),
            }
        }
    )
    mod = load_tool("template_complexity")
    rows = mod.main(site=object(), out_path=tmp_path / "cplx.json")
    saved = json.loads((tmp_path / "cplx.json").read_text(encoding="utf-8"))
    assert isinstance(saved, list)

    titles = {r["title"] for r in rows}
    assert "Template:Target" in titles
    assert "Template:Func/part" in titles  # 功能子页纳入复杂度范围
    assert "Template:RealRedir" not in titles  # 重定向不是复杂模板
    assert "Template:Target/doc" not in titles  # /doc 不纳入

    by_title = {r["title"]: r for r in rows}
    t = by_title["Template:Target"]
    for key in (
        "title",
        "len",
        "parser_funcs",
        "func_kinds",
        "max_depth",
        "uses_module",
        "n_templates_called",
        "score",
    ):
        assert key in t
    assert t["score"] == pytest.approx(
        t["parser_funcs"] * 3 + t["max_depth"] * 2 + t["len"] / 200
    )

    n = by_title["Template:Noisy"]
    assert n["parser_funcs"] == 0  # 注释和 noinclude 示例里的 #if/#expr 不计
    assert n["uses_module"] is False  # nowiki 里的 #invoke 不算已用模块
    assert (
        n["n_templates_called"] == 2
    )  # Outer + Inner，不含 {{{param}}} 与 noinclude 示例
    assert n["max_depth"] == 2


def test_complexity_max_depth_ignores_triple_braces():
    mod = load_tool("template_complexity")
    assert mod.max_depth("{{{a|{{{b}}}}}}") == 0
    assert mod.max_depth("{{A|{{{p|}}}{{B}}}}") == 2


def test_complexity_max_depth_sibling_after_nested_close():
    mod = load_tool("template_complexity")
    assert mod.max_depth("{{A|{{B|{{C|1}}}}}}{{D}}") == 3
    assert mod.max_depth("{{A|{{B|{{C|1}}}}}}") == 3
    assert mod.max_depth("{{A}} {{B}} {{C}}") == 1
    assert mod.max_depth("{{{p|{{A}}}}}{{B}}") == 1
    assert mod.max_depth("{{A|{{{p|{{B}}}}}}}{{C}}") == 2
    assert mod.max_depth("plain text {{{p}}}") == 0


def test_complexity_zero_nesting_wording_matches_depth_filter(
    tmp_path, monkeypatch, wiki_stubs, capsys
):
    wiki_stubs["set_pages"](
        {
            10: {
                "Template:Plain": "no template here",
                "Template:One": "{{A}}",
                "Template:Two": "{{A|{{B}}}}",
                "Template:Three": "{{A|{{B|{{C}}}}}}",
            }
        }
    )
    mod = load_tool("template_complexity")
    rows = mod.main(site=object(), out_path=tmp_path / "c.json")
    assert {r["title"]: r["max_depth"] for r in rows} == {
        "Template:Plain": 0,
        "Template:One": 1,
        "Template:Two": 2,
        "Template:Three": 3,
    }
    out = capsys.readouterr().out
    assert "零 parser function 且嵌套深度不超过 2 的简单模板数: 3" in out
    assert "零嵌套" not in out


def test_complexity_failure_preserves_existing_report(
    tmp_path, monkeypatch, wiki_stubs
):
    mod = load_tool("template_complexity")
    out = tmp_path / "cplx.json"
    out.write_text("[]", encoding="utf-8")
    wiki_stubs["state"]["fetch"] = lambda *a: (_ for _ in ()).throw(
        ValueError("缺正文")
    )
    with pytest.raises(ValueError):
        mod.main(site=object(), out_path=out)
    assert out.read_text(encoding="utf-8") == "[]"


# ── scan_ringa_nested ────────────────────────────────────────


def test_scan_ringa_nested_real_refs_aliases_and_masking(monkeypatch, capsys):
    pages = {
        "N1_plain_ref": "<ref>正文 {{Ringa|音}} 尾</ref>",
        "N2_template_prefix": '<ref name="a">说明 {{Template:Ringa}} 尾</ref>',
        "N3_space_after_open": "<ref>说明 {{ Ringa|1 }}</ref>",
        "N4_param_ref": '<ref group="注">引用 {{ringa}} 和 {{Ringa2}}</ref>',
        "R1_selfclose_then_ringa": '<ref name="a"/>前文 {{Ringa}} <ref name="b">普通注脚</ref>',
        "R2_outside_ref": "<ref>普通脚注</ref> {{Template:Ringa}}",
        "R3_other_tpl_in_ref": "<ref>引用 {{RingaX}} 而非 Ringa</ref> 正文 {{Ringa}}",
        "C1_comment_ref_and_real_ringa": "<!-- <ref>{{Ringa}}</ref> --> 正文 {{Ringa}}",
        "C2_nowiki_ref_and_real_ringa": "<nowiki><ref>{{Ringa}}</ref></nowiki>{{Ringa}}",
        "C3_only_comment_ringa": "<!-- <ref>{{Ringa}}</ref> -->",
        "C4_only_nowiki_ringa": "<nowiki>{{Ringa}}</nowiki>",
        "C5_only_code_ringa": "<code><ref>{{Ringa}}</ref></code>",
        "C6_other_title": "<ref>{{Ringa extra}}</ref>",
    }

    class FakeTpl:
        def embeddedin(self, namespaces=0):
            assert namespaces == 0
            return [
                types.SimpleNamespace(text=text, title=lambda t=t: t)
                for t, text in pages.items()
            ]

    mod = load_module("scan_ringa_nested", "src/oneoff/scan_ringa_nested.py")
    monkeypatch.setattr(mod.pywikibot, "Site", lambda *a, **kw: object())
    monkeypatch.setattr(mod.pywikibot, "Page", lambda site, title: FakeTpl())
    monkeypatch.setattr(sys, "argv", ["scan_ringa_nested.py"])

    mod.main()
    out = capsys.readouterr().out
    head = out.split("\n未检出嵌套", 1)[0]
    nested_titles = {line[4:] for line in head.splitlines() if line.startswith("  - ")}
    expected_nested = {
        "N1_plain_ref",
        "N2_template_prefix",
        "N3_space_after_open",
        "N4_param_ref",
    }
    assert nested_titles == expected_nested
    assert f"嵌套在 <ref> 内（脚注失效 + 引用错误）: {len(expected_nested)} 页" in out
    expected_normal = {
        "R1_selfclose_then_ringa",
        "R2_outside_ref",
        "R3_other_tpl_in_ref",
        "C1_comment_ref_and_real_ringa",
        "C2_nowiki_ref_and_real_ringa",
    }
    assert f"未检出嵌套: {len(expected_normal)} 页" in out
    assert "C3_only_comment_ringa" not in out
    assert "C4_only_nowiki_ringa" not in out


# ── audit_wikipedia_links ────────────────────────────────────

aw = load_module("audit_wikipedia_links", "src/tools/audit_wikipedia_links.py")


def test_wikipedia_canonical_keys_and_active_text(monkeypatch, wiki_stubs):
    wiki_stubs["set_pages"](
        {
            0: {
                "P1": "[[wikipedia:en:Aster_tataricus|紫菀]] [[wikipedia:Aster tataricus]] [[Wikipedia:EN: aster tataricus]]",
                "P2": "[[wikipedia:ja: 東京都 ]] [[wikipedia:zh-hant:Some_Page]]",
                "P3": "[[wikipedia:Kaiji_Tang]] [[wikipedia:Foo bar#History|bar]]",
                "P4": "<!-- [[wikipedia:en:Commented]] --> <nowiki>[[wikipedia:en:NoWiki]]</nowiki>",
                "P5": "",
            }
        }
    )
    calls = []
    orig_fetch = wiki_stubs["state"]["fetch"]

    def spy(ns, filterredir, categories):
        calls.append(ns)
        return orig_fetch(ns, filterredir, categories)

    wiki_stubs["state"]["fetch"] = spy
    hits, total = aw.scan(site=object())

    assert 0 in calls  # 走共享 read_namespace 抓主空间
    assert total == 5  # 含空正文页在内的完整主空间页数
    assert set(hits["en"]["Aster tataricus"]) == {"P1"}
    assert "Aster_tataricus" not in hits["en"]
    assert set(hits["ja"]["東京都"]) == {"P2"}
    assert set(hits["zh-hant"]["Some Page"]) == {"P2"}
    assert set(hits["en"]["Kaiji Tang"]) == {"P3"}
    assert set(hits["en"]["Foo bar"]) == {"P3"}
    assert "Commented" not in hits["en"] and "NoWiki" not in hits["en"]
    # 消费者兼容：hits.get(lang, {}).get(orig, ()) 可用
    assert hits.get("es", {}).get("Missing", ()) == ()


def test_wikipedia_scan_incomplete_raises(monkeypatch, wiki_stubs):
    def boom(ns, filterredir, categories):
        raise ValueError("主空间正文缺失")

    wiki_stubs["state"]["fetch"] = boom
    with pytest.raises(ValueError):
        aw.scan(site=object())


def test_tools_with_real_shared_helpers(tmp_path, monkeypatch):
    """不替换 src.wiki_read / src.wiki_text，仅伪造 site 的 allpages/simple_request 边界。"""
    # 确保使用 check.py 挂入的真实共享模块
    import src.wiki_read as real_wr
    import src.wiki_text as real_wt

    assert Path(real_wr.__file__).is_file()
    assert Path(real_wt.__file__).is_file()

    ns_data = {
        828: {"Module:Utils": "return 1", "Module:Init/doc": "doc"},
        10: {
            "Template:Alpha": "<onlyinclude>[[Category:内]]</onlyinclude>[[Category:外]]",
            "Template:Beta": "b",
            "Template:Beta/doc": "{{Beta}} 示例",
        },
        0: {
            "角色:X": "{{模板:Alpha}} [[wikipedia:Kaiji_Tang]]",
            "角色:Y": "<!-- {{Alpha}} --> [[wikipedia:en:Kaiji Tang#Sec]]",
        },
    }

    class FakeTitlePage:
        def __init__(self, t):
            self._t = t

        def title(self, *a, **kw):
            return self._t

    class RealHelperSite:
        def allpages(self, namespace, **kw):
            return [FakeTitlePage(t) for t in ns_data.get(namespace, {})]

        def simple_request(self, **params):
            def submit():
                if params.get("meta") == "siteinfo":
                    return {"query": {"statistics": {"articles": len(ns_data[0])}}}
                prop = params.get("prop", "info")
                pages = []
                for i, t in enumerate(params["titles"].split("|"), start=1):
                    p = {
                        "pageid": i,
                        "title": t,
                        "revisions": [
                            {
                                "revid": 100 + i,
                                "slots": {"main": {"content": ns_data_text(t)}},
                            }
                        ],
                    }
                    if "categories" in prop:
                        p["categories"] = [{"title": "Category:模板"}]
                    pages.append(p)
                return {"query": {"pages": pages}}

            return type("R", (), {"submit": staticmethod(submit)})()

    def ns_data_text(full):
        for d in ns_data.values():
            if full in d:
                return d[full]
        raise KeyError(full)

    class FakeCat:
        def __init__(self, site, title):
            pass

        def members(self):
            return iter(())

    monkeypatch.setattr(pywikibot, "Site", lambda *a, **kw: RealHelperSite())
    monkeypatch.setattr(pywikibot, "Category", FakeCat)

    fake_site = RealHelperSite()

    dm = load_tool("dump_modules")
    manifest = dm.main(outdir=tmp_path / "m", site=fake_site)
    assert manifest["modules"] == {"Utils": "Utils.lua"}

    rt = load_tool("recheck_template_usage")
    res = rt.main(out_dir=tmp_path / "r", site=fake_site)
    # 真实 active_text 掩蔽 <!-- {{Alpha}} -->；{{模板:Alpha}} 前缀别名识别
    assert res["Alpha"] == ["角色:X"]
    # Beta 只有自身 /doc 引用，归入零非 doc 引用且不算跨模板 doc_only
    assert res["Beta"] == []

    ti = load_tool("template_inventory")
    inv_res = ti.main(site=fake_site, out_path=tmp_path / "i.json")
    assert inv_res["inventory"]["Template:Alpha"]["cats_leaked_outside_noinclude"] == [
        "内"
    ]

    tc = load_tool("template_complexity")
    rows = tc.main(site=fake_site, out_path=tmp_path / "c.json")
    assert {r["title"] for r in rows} == {"Template:Alpha", "Template:Beta"}

    hits, total = aw.scan(site=fake_site)
    assert total == 2
    assert hits["en"]["Kaiji Tang"] == {"角色:X", "角色:Y"}


# ── R20 regressions ───────────────────────────────────────────


def test_inventory_nested_braces_and_shared_param(tmp_path, monkeypatch, wiki_stubs):
    mod = load_tool("template_inventory")
    nested = "{{Documentation|content={{Foo}}}}"
    both = "{{Documentation|content={{A|{{B}}}}|1=Shared/doc}}"
    assert mod.extract_doc_call(nested) == nested
    assert mod.parse_doc_params(nested) == (True, None)
    assert mod.doc_content_param(nested) is True
    assert mod.extract_doc_call(both) == both
    assert mod.parse_doc_params(both) == (True, "Shared/doc")
    # 负对照：content 空白或无共享页时不误判
    assert mod.parse_doc_params("{{Documentation|content={{Foo}}|1=   }}") == (
        True,
        None,
    )
    assert (
        mod.parse_doc_params("{{Documentation|content=   |1=Shared/doc}}")[0] is False
    )

    wiki_stubs["set_pages"](
        {
            10: {
                "Template:Both": both,
                "Template:Shared/doc": "共享文档",
            }
        }
    )

    class FakeCat:
        def __init__(self, site, title):
            pass

        def members(self):
            return iter(())

    monkeypatch.setattr(pywikibot, "Category", FakeCat)
    inv = mod.main(site=object(), out_path=tmp_path / "inv.json")["inventory"]
    row = inv["Template:Both"]
    assert row["doc_via_content_param"] is True
    assert row["shared_doc_page"] == "Template:Shared/doc"
    assert row["has_shared_doc"] is True
    assert row["has_any_doc"] is True


def test_complexity_score_uses_transcluded_length_only(
    tmp_path, monkeypatch, wiki_stubs
):
    base = "{{#if:a|b}}"
    noisy = base + "<noinclude>" + "字" * 20000 + "</noinclude>"
    wiki_stubs["set_pages"](
        {
            10: {
                "Template:Plain": base,
                "Template:NoisyDoc": noisy,
                "Template:Comment": base + "<!--" + "文" * 20000 + "-->",
                "Template:ExtraFunc": base + "{{#expr:1+2}}",
            }
        }
    )
    mod = load_tool("template_complexity")
    rows = mod.main(site=object(), out_path=tmp_path / "c.json")
    by_title = {r["title"]: r for r in rows}
    plain = by_title["Template:Plain"]
    doc = by_title["Template:NoisyDoc"]
    assert plain["score"] == pytest.approx(doc["score"])
    assert plain["len"] == doc["len"] == by_title["Template:Comment"]["len"]
    assert doc["source_len"] > plain["source_len"] + 19000
    assert by_title["Template:ExtraFunc"]["score"] > plain["score"]


def test_wikipedia_language_codes_namespaces_and_empty_targets(monkeypatch, wiki_stubs):
    wiki_stubs["set_pages"](
        {
            0: {
                "P1": (
                    "[[wikipedia:Category:Living people]] [[wikipedia:zh:测试]] "
                    "[[wikipedia:en:]] [[wikipedia:]] [[wikipedia:Category:]] "
                    "[[wikipedia:zh-min-nan:Foo]] [[wikipedia:bat-smg:Bar]] "
                    "[[wikipedia:Foo:Bar]] [[wikipedia:Unknownlang:Title]] "
                    "[[wikipedia:en:Category:Living people]]"
                )
            }
        }
    )
    hits, total = aw.scan(site=object())
    assert total == 1
    assert hits["en"]["Category:Living people"] == {"P1"}
    assert "category" not in hits
    assert "Living people" not in hits.get("category", {})
    assert "En:" not in hits["en"] and "en:" not in hits["en"]
    assert "Category:" not in hits["en"]
    assert set(hits["zh"]) == {"测试"}
    assert "Foo" in hits["zh-min-nan"]
    assert "Bar" in hits["bat-smg"]
    # 未知前缀不猜语言码，保留原目标单列
    assert "foo" not in hits and "unknownlang" not in hits
    found_targets = {
        t
        for group in hits.values()
        for t in group
        if t in ("Foo:Bar", "Unknownlang:Title")
    }
    assert found_targets == {"Foo:Bar", "Unknownlang:Title"}
    unknown_keys = [
        k
        for k, group in hits.items()
        if "Foo:Bar" in group or "Unknownlang:Title" in group
    ]
    assert len(unknown_keys) == 1
