"""NekoQuote 月表部署的三方基线与失败恢复（离线，不触 wiki）。"""

import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import pywikibot as pwb
from pywikibot.exceptions import EditConflictError, PageCreatedConflictError

sys.path.insert(0, str(Path(__file__).parents[1]))
import src.nekoquote as pkg

MONTH = "Module:NekoQuote/2026-01"
DOC = MONTH + "/doc"


class FakeSite:
    def login(self):
        return None

    def user(self):
        return "IchiSanNi"


class FakeWiki:
    """可注入竞争与失败的页面存储。"""

    def __init__(self, pages, behavior):
        self.pages = pages
        self.behavior = behavior
        self.saved = []
        self.revisions = {title: 1 for title in pages}

    def page(self, title):
        return FakePage(self, title)


class FakePage:
    def __init__(self, harness, title):
        self.harness = harness
        self.title = title
        self.text = harness.pages.get(title, "")
        self.revid = harness.revisions.get(title)

    @property
    def latest_revision(self):
        return SimpleNamespace(revid=self.revid)

    def exists(self):
        return self.title in self.harness.pages

    def concurrent_edit(self, behavior_name) -> bool:
        """在保存边界前插入一次月表并发编辑。"""
        if self.title != MONTH or not self.harness.behavior.pop(behavior_name, False):
            return False
        self.harness.pages[self.title] = "CONCURRENT HUMAN EDIT"
        self.harness.revisions[self.title] = (
            self.harness.revisions.get(self.title, 0) + 1
        )
        return True

    def check_conflicts(self, kwargs):
        if kwargs.get("createonly") and self.title in self.harness.pages:
            raise PageCreatedConflictError(1)
        if "baserevid" in kwargs and kwargs["baserevid"] != self.harness.revisions.get(
            self.title
        ):
            raise EditConflictError(1)

    def save(self, **kwargs):
        fail_map = self.harness.behavior.get("fail_titles_once", {})
        if self.title in fail_map:
            exc = fail_map.pop(self.title)
            raise exc
        if self.title == MONTH and self.harness.behavior.pop("fail_month_once", False):
            raise RuntimeError("injected month failure")
        if self.concurrent_edit("create_race") and kwargs.get("createonly"):
            raise PageCreatedConflictError(1)
        self.concurrent_edit("edit_race")
        self.check_conflicts(kwargs)
        if self.title == DOC and self.harness.behavior.pop("fail_doc_once", False):
            raise RuntimeError("injected doc failure")
        saved_text = self.text.rstrip("\n")
        tamper = self.harness.behavior.get("tamper_save", {}).pop(self.title, None)
        if tamper is not None:
            saved_text = tamper
        self.harness.pages[self.title] = saved_text
        self.harness.revisions[self.title] = (
            self.harness.revisions.get(self.title, 0) + 1
        )
        self.harness.saved.append(self.title)


def run_deploy(
    monkeypatch,
    tmp_path,
    online: str | None,
    live: str | None,
    local: str,
    *,
    doc: str | None = "{{NekoQuoteDoc}}",
    wiki: dict | None = None,
    behavior: dict | None = None,
):
    (tmp_path / "lua").mkdir(exist_ok=True)
    (tmp_path / "lua_live").mkdir(exist_ok=True)
    (tmp_path / "main.lua").write_text("MAIN\n", encoding="utf-8")
    (tmp_path / "lua" / "2026-01.lua").write_text(local, encoding="utf-8")
    if live is not None:
        (tmp_path / "lua_live" / "2026-01.lua").write_text(live, encoding="utf-8")
    monkeypatch.setattr(pkg, "DATA", tmp_path)

    # API 读到的页面没有文件尾换行；保存时 MediaWiki 同样会剥掉它。
    wiki = {"Module:NekoQuote": "MAIN"} if wiki is None else wiki
    wiki.setdefault("Module:NekoQuote", "MAIN")
    if online is not None:
        wiki.setdefault(MONTH, online)
    if doc is not None:
        wiki.setdefault(DOC, doc)
    harness = FakeWiki(wiki, {} if behavior is None else behavior)
    monkeypatch.setattr(pwb, "Site", lambda *args: FakeSite())
    monkeypatch.setattr(pwb, "Page", lambda site, title: harness.page(title))
    from src.nekoquote import bootstrap, verify_rt

    # 本夹具为单月部署场景，使用可区分的纯文本；真实 Lua 校验在全链测试覆盖。
    monkeypatch.setattr(bootstrap, "needed", lambda: False)
    monkeypatch.setattr(verify_rt, "main", lambda: 0)
    monkeypatch.setattr(sys, "argv", ["deploy"])
    monkeypatch.delitem(sys.modules, "src.nekoquote.deploy", raising=False)
    try:
        runpy.run_module("src.nekoquote.deploy", run_name="__main__")
    except SystemExit as exc:
        code = int(exc.code or 0)
    else:
        code = 0
    return code, wiki, harness.saved


def test_normal_update_ignores_mediawiki_trailing_newline_difference(
    monkeypatch, tmp_path
):
    code, wiki, saved = run_deploy(
        monkeypatch, tmp_path, "OLD DEPLOYED", "OLD DEPLOYED\n", "NEW LOCAL\n"
    )
    assert code == 0
    assert wiki[MONTH] == "NEW LOCAL"
    assert saved == [MONTH]


def test_online_drift_aborts_without_overwrite(monkeypatch, tmp_path):
    code, wiki, saved = run_deploy(
        monkeypatch, tmp_path, "HUMAN EDIT", "OLD DEPLOYED\n", "NEW LOCAL\n"
    )
    assert code == 1
    assert wiki[MONTH] == "HUMAN EDIT"
    assert saved == []


def test_snapshot_lag_with_matching_online_is_noop(monkeypatch, tmp_path):
    code, _, saved = run_deploy(
        monkeypatch, tmp_path, "NEW LOCAL", "OLD DEPLOYED\n", "NEW LOCAL\n"
    )
    assert code == 0
    assert saved == []


def test_existing_page_without_baseline_aborts(monkeypatch, tmp_path):
    code, wiki, saved = run_deploy(
        monkeypatch, tmp_path, "HUMAN EDIT", None, "NEW LOCAL\n"
    )
    assert code == 1
    assert wiki[MONTH] == "HUMAN EDIT"
    assert saved == []


def test_new_page_creation_race_aborts_without_overwrite(monkeypatch, tmp_path):
    code, wiki, saved = run_deploy(
        monkeypatch,
        tmp_path,
        None,
        None,
        "NEW LOCAL",
        behavior={"create_race": True},
    )
    assert code == 1
    assert wiki[MONTH] == "CONCURRENT HUMAN EDIT"
    assert MONTH not in saved


def test_existing_page_edit_race_aborts_without_overwrite(monkeypatch, tmp_path):
    code, wiki, saved = run_deploy(
        monkeypatch,
        tmp_path,
        "OLD",
        "OLD\n",
        "NEW\n",
        behavior={"edit_race": True},
    )
    assert code == 1
    assert wiki[MONTH] == "CONCURRENT HUMAN EDIT"
    assert MONTH not in saved


def test_doc_failure_is_retried_when_month_matches_snapshot(monkeypatch, tmp_path):
    wiki = {}
    behavior = {"fail_doc_once": True}
    with pytest.raises(RuntimeError, match="injected doc failure"):
        run_deploy(
            monkeypatch,
            tmp_path,
            "OLD",
            "OLD",
            "NEW",
            doc=None,
            wiki=wiki,
            behavior=behavior,
        )
    assert wiki[MONTH] == "NEW"
    assert DOC not in wiki

    code, wiki, saved = run_deploy(
        monkeypatch,
        tmp_path,
        "OLD",
        "OLD",
        "NEW",
        doc=None,
        wiki=wiki,
        behavior=behavior,
    )
    assert code == 0
    assert wiki[DOC] == "{{NekoQuoteDoc}}"
    assert saved == [DOC]


def test_deleted_month_page_with_baseline_is_not_recreated(monkeypatch, tmp_path):
    code, wiki, saved = run_deploy(
        monkeypatch, tmp_path, None, "OLD DEPLOYED\n", "NEW LOCAL\n", doc=None
    )
    assert code == 1
    assert MONTH not in wiki
    assert saved == []
    assert (tmp_path / "lua_live" / "2026-01.lua").read_text(
        encoding="utf-8"
    ) == "OLD DEPLOYED\n"


def test_existing_doc_human_content_is_preserved_not_clobbered(monkeypatch, tmp_path):
    code, wiki, saved = run_deploy(
        monkeypatch,
        tmp_path,
        "NEW LOCAL",
        "OLD",
        "NEW LOCAL",
        doc="人工补充说明，请勿删除",
    )
    assert code == 0
    assert "人工补充说明，请勿删除" in wiki[DOC]
    assert "{{NekoQuoteDoc}}" in wiki[DOC]
    assert saved == [DOC]


def test_independent_readback_mismatch_fails_without_updating_baseline(
    monkeypatch, tmp_path
):
    live_path = tmp_path / "lua_live" / "2026-01.lua"
    live_path.parent.mkdir(exist_ok=True)
    live_path.write_text("OLD DEPLOYED\n", encoding="utf-8")
    code, wiki, _ = run_deploy(
        monkeypatch,
        tmp_path,
        "OLD DEPLOYED",
        "OLD DEPLOYED\n",
        "NEW LOCAL\n",
        behavior={"tamper_save": {MONTH: "SERVER REVERTED CONTENT"}},
    )
    assert code == 1
    assert wiki[MONTH] == "SERVER REVERTED CONTENT"
    assert live_path.read_text(encoding="utf-8") == "OLD DEPLOYED\n"


def run_months_deploy(monkeypatch, data: Path, wiki: dict, behavior: dict):
    from src.nekoquote import deploy

    harness = FakeWiki(wiki, behavior)
    monkeypatch.setattr(deploy, "DATA", data)
    monkeypatch.setattr(pwb, "Site", lambda *args: FakeSite())
    monkeypatch.setattr(pwb, "Page", lambda site, title: harness.page(title))
    return deploy.main(), wiki, harness.saved


def test_partial_months_then_new_push_same_month_deploys_cleanly(monkeypatch, tmp_path):
    m1, m2 = "Module:NekoQuote/2026-01", "Module:NekoQuote/2026-02"
    d1, d2 = m1 + "/doc", m2 + "/doc"
    data = tmp_path / "data"
    (data / "lua").mkdir(parents=True)
    (data / "lua_live").mkdir()
    (data / "main.lua").write_text("MAIN\n", encoding="utf-8")
    for month, base in (("2026-01", "BASE1"), ("2026-02", "BASE2")):
        (data / "lua_live" / f"{month}.lua").write_text(base + "\n", encoding="utf-8")
    (data / "lua" / "2026-01.lua").write_text("BASE1+T1\n", encoding="utf-8")
    (data / "lua" / "2026-02.lua").write_text("BASE2+T2\n", encoding="utf-8")

    wiki = {
        "Module:NekoQuote": "MAIN",
        m1: "BASE1",
        m2: "BASE2",
        d1: "{{NekoQuoteDoc}}",
        d2: "{{NekoQuoteDoc}}",
    }
    behavior = {"fail_titles_once": {m2: EditConflictError(1)}}
    code, wiki, _ = run_months_deploy(monkeypatch, data, wiki, behavior)
    assert code == 1
    assert wiki[m1] == "BASE1+T1"
    assert wiki[m2] == "BASE2"
    assert (data / "lua_live" / "2026-01.lua").read_text(
        encoding="utf-8"
    ) == "BASE1+T1\n"
    assert (data / "lua_live" / "2026-02.lua").read_text(encoding="utf-8") == "BASE2\n"

    # 同月又有新推：本地构建变为 BASE1+T1+T3，线上 M1 已是上一轮部分部署的 BASE1+T1。
    (data / "lua" / "2026-01.lua").write_text("BASE1+T1+T3\n", encoding="utf-8")
    code, wiki, saved = run_months_deploy(monkeypatch, data, wiki, behavior)
    assert code == 0
    assert wiki[m1] == "BASE1+T1+T3"
    assert wiki[m2] == "BASE2+T2"
    assert set(saved) == {m1, m2}
    for month in ("2026-01", "2026-02"):
        assert (data / "lua_live" / f"{month}.lua").read_bytes() == (
            data / "lua" / f"{month}.lua"
        ).read_bytes()


def test_main_module_update_saves_and_reads_back(monkeypatch, tmp_path):
    code, wiki, saved = run_deploy(
        monkeypatch,
        tmp_path,
        "OLD DEPLOYED",
        "OLD DEPLOYED\n",
        "NEW LOCAL\n",
        wiki={"Module:NekoQuote": "STALE MAIN"},
    )
    assert code == 0
    assert wiki["Module:NekoQuote"] == "MAIN"
    assert saved == ["Module:NekoQuote", MONTH]


def test_partial_deploy_does_not_overwrite_human_edit_on_pending_month(
    monkeypatch, tmp_path
):
    m1, m2 = "Module:NekoQuote/2026-01", "Module:NekoQuote/2026-02"
    data = tmp_path / "data"
    (data / "lua").mkdir(parents=True)
    (data / "lua_live").mkdir()
    (data / "main.lua").write_text("MAIN\n", encoding="utf-8")
    for month, base in (("2026-01", "BASE1"), ("2026-02", "BASE2")):
        (data / "lua_live" / f"{month}.lua").write_text(base + "\n", encoding="utf-8")
    (data / "lua" / "2026-01.lua").write_text("BASE1+T1\n", encoding="utf-8")
    (data / "lua" / "2026-02.lua").write_text("BASE2+T2\n", encoding="utf-8")
    wiki = {
        "Module:NekoQuote": "MAIN",
        m1: "BASE1",
        m2: "BASE2",
        m1 + "/doc": "{{NekoQuoteDoc}}",
        m2 + "/doc": "{{NekoQuoteDoc}}",
    }
    behavior = {"fail_titles_once": {m2: EditConflictError(1)}}
    code, wiki, _ = run_months_deploy(monkeypatch, data, wiki, behavior)
    assert code == 1

    wiki[m1] = "人工在 wiki 上改过的月表"
    (data / "lua" / "2026-01.lua").write_text("BASE1+T1+T3\n", encoding="utf-8")
    code, wiki, _ = run_months_deploy(monkeypatch, data, wiki, behavior)
    assert code == 1
    assert wiki[m1] == "人工在 wiki 上改过的月表"
    assert (data / "lua_live" / "2026-01.lua").read_text(
        encoding="utf-8"
    ) == "BASE1+T1\n"
