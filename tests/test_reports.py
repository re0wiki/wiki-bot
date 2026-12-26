"""只读/正式任务共用的报告提交边界。"""

import json
from collections import Counter
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from repo_loader import load_module

import pywikibot as pwb
from pywikibot import config, maintenance
from pywikibot.cosmetic_changes import CANCEL, CosmeticChangesToolkit
from pywikibot.site import BaseSite
from src.jobs import report_job as runner
from src.jobs.jobs import jobs
from src.jobs.run_job import build_cmd
from src.reports import add, link, publish, render
from src.scripts import re0_category, re0_tab_sync


def test_scheduled_reports_have_one_owner_and_only_full_jobs_publish():
    from src import reports

    commands = [j for j in jobs if j.name in reports.JOBS]
    assert len(commands) == len(reports.JOBS) == len(set(reports.JOBS.values()))
    assert set(reports.TITLES) == set(reports.JOBS.values()) | {
        "cat_sync",
        "tab_sync",
        "transfer_sync",
        "reports",
    }
    for j in commands:
        assert build_cmd(j.cmd)[1] == "src/jobs/report_job.py"
        assert build_cmd(j.cmd, True)[1] == "pwb/pwb.py"
    for slug in reports.PAGES:
        assert reports.include(slug) in reports.overview()
    for slug in reports.PARTS:
        assert reports.include(slug) in render(slug.partition("/")[0], [])


def test_nested_capture_and_duplicate_order():
    with maintenance.capture() as outer:
        add("B")
        with maintenance.capture() as inner:
            add("C")
            maintenance.incomplete()
            maintenance.complete()
        add("A")
        add("B")
        maintenance.complete()
    assert not inner.completed and outer.completed and not maintenance.active()
    assert render("move", outer.events).endswith("（2）\n* A\n* B\n")


def test_report_paragraphs_separate_notices_labels_and_includes():
    from src import reports

    events = [("item", reports.MANUAL, x) for x in ("甲", "乙")]
    text = render("transfer_sync", events)
    notice, intro, group, label, child = text.rstrip().split("\n\n")
    assert notice.endswith("</noinclude>") and intro.startswith("多个中文页")
    assert group == "'''需要人工处理'''（2）\n* 乙\n* 甲"
    assert label.endswith("|建页限制]]'''")
    assert child == reports.include("transfer_sync/targets")
    assert "</noinclude>\n\n（无）" in render("image_sync", [])
    assert "'''词干重定向'''\n\n（无）" in render("redirect", [])
    assert "不要直接修改报告。\n\n各项独立刷新" in reports.overview()


def test_report_markup_does_not_leave_empty_paragraphs_before_headings():
    from src import reports

    cat = re0_category.build_report(Counter(), [], [], {"Browse"}, {})
    tab = re0_tab_sync.build_report([], [])
    for text in (cat, tab):
        assert "\n\n</noinclude>\n===" not in text
    assert "持续存在的才需人工处理。\n\n（无）" in cat
    assert "\n__NOEDITSECTION__\n\n" not in reports.overview()


def test_empty_tab_inventory_cannot_clear_last_report(monkeypatch):
    monkeypatch.setattr(re0_tab_sync, "script_args", Mock())
    monkeypatch.setattr(re0_tab_sync, "zh_site", Mock())
    monkeypatch.setattr(pwb, "Site", Mock())
    monkeypatch.setattr(re0_tab_sync, "scan_zh", lambda *_: ({}, {}, {}))
    update = Mock()
    monkeypatch.setattr(re0_tab_sync.reports, "publish", update)
    with pytest.raises(ValueError, match="快照为空"):
        re0_tab_sync.main()
    update.assert_not_called()


def test_reports_transclude_only_work_queues():
    cat = re0_category.build_report(Counter(), [], [], {"Excluded"}, {})
    tab = re0_tab_sync.build_report(["待办"], [])
    assert "<noinclude>" in cat and cat.index("Excluded") < cat.index("</noinclude>")
    assert "<noinclude>" in tab and tab.index("待办") > tab.index("</noinclude>")
    bad = re0_tab_sync.build_report(
        [], [("Category:示例", ["[[Category:误归类]]{{T}}\n~~~~"])]
    )
    assert (
        "[[:Category:示例]]" in bad and "[[Category:" not in bad and "{{T}}" not in bad
    )


def test_fork_emits_structured_errors_only_during_capture(monkeypatch):
    toolkit = object.__new__(CosmeticChangesToolkit)
    toolkit.title = "测试"
    toolkit.ignore = CANCEL.METHOD
    monkeypatch.setattr(pwb, "error", lambda *_: None)
    monkeypatch.setattr(pwb, "warning", lambda *_: None)

    def fail(text):
        raise ValueError("不要公开异常详情")

    with maintenance.capture() as batch:
        assert toolkit.safe_execute(fail, "原文") == "原文"
        assert not batch.completed
    assert toolkit.safe_execute(fail, "原文") == "原文"
    assert batch.events == [("cosmetic", "测试", "fail", "ValueError")]


@pytest.fixture
def wiki(monkeypatch):
    site = SimpleNamespace(
        code="zh",
        family=SimpleNamespace(name="re0"),
        login=lambda: None,
        user=lambda: "IchiSanNi",
    )
    pages = {}
    writes = []

    class Page:
        def __init__(self, site, title):
            self.title = title
            self.text = pages.get(title, "")
            self.latest_revision = SimpleNamespace(revid=17)

        def exists(self):
            return self.title in pages

        def save(self, **kwargs):
            writes.append((self.title, kwargs))
            pages[self.title] = self.text.rstrip("\n")

    monkeypatch.setattr(pwb, "Page", Page)
    monkeypatch.setattr(config, "simulate", False)
    return site, pages, writes


def test_write_bound_create_update_empty_and_preview(monkeypatch, wiki):
    site, pages, writes = wiki
    target = "User:IchiSanNi/move"
    publish(site, target, "冲突\n", "报告")
    assert writes[0][1]["createonly"] and writes[0][1]["bot"]
    publish(site, target, "冲突\r\n", "报告")
    assert len(writes) == 1
    monkeypatch.setattr(config, "simulate", True)
    publish(site, target, "（无）", "报告")
    assert len(writes) == 1 and pages[target] == "冲突"
    monkeypatch.setattr(config, "simulate", False)
    publish(site, target, "（无）", "报告")
    assert len(writes) == 2 and pages[target] == "（无）"
    assert writes[-1][1]["baserevid"] == 17 and writes[-1][1]["nocreate"]
    with pytest.raises(ValueError):
        publish(site, "角色:正文", "文本", "报告")
    site.code = "en"
    with pytest.raises(RuntimeError):
        publish(site, target, "文本", "报告")
    assert len(writes) == 2


def test_report_detects_readback_mismatch(monkeypatch, wiki):
    site, _, _ = wiki
    monkeypatch.setattr(pwb.Page, "save", lambda *a, **kw: None)
    with pytest.raises(RuntimeError, match="回读"):
        publish(site, "User:IchiSanNi/move", "待办", "报告")


def test_report_links_are_inert():
    assert link("File:X.jpg") == "[[:File:X.jpg]]"
    assert link("Category:X", "en") == "[[:en:Category:X]]"
    for title in ("X]]\n[[Category:错误", "</nowiki>{{恶意}}", "{{a|b}}", "~~~~"):
        out = link(title)
        assert "[[Category" not in out and "{{" not in out and "~~~~" not in out
        assert "\n" not in out and "</nowiki>" not in out


def test_claim_snapshot_is_independent_of_missing_zh_titles():
    from src.scripts.re0_category import source_reports

    pages = {
        "角色:甲": ("[[en:Old]]", set(), 1),
        "角色:甲 Iscar": ("[[en:New]]", set(), 2),
        "角色:乙": ("[[en:Gone]]", set(), 3),
        "中文原创": ("<!--[[en:New]]-->", set(), 4),
    }
    resolved = {
        "Old": {"title": "New"},
        "New": {"title": "New"},
        "Gone": {"title": "Gone", "missing": True},
    }
    claims, dead = source_reports(pages, resolved)
    assert "[[:en:New]]" in claims and "角色:甲" in claims and "角色:甲 Iscar" in claims
    assert "中文原创" not in claims
    assert len(dead) == 1 and "[[:en:Gone]]" in dead[0] and "角色:乙" in dead[0]
    pages.pop("角色:甲")
    assert "角色:甲 Iscar" not in source_reports(pages, resolved)[0]
    del resolved["Gone"]
    with pytest.raises(KeyError):
        source_reports(pages, resolved)


def test_fork_interwiki_both_abort_paths(tmp_path, monkeypatch):
    iw = load_module("report_interwiki", "pwb/scripts/interwiki.py")
    zh, en = BaseSite("zh", "re0"), BaseSite("en", "re0")
    monkeypatch.setattr(config, "base_dir", str(tmp_path))
    monkeypatch.setattr(config, "simulate", True)
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: zh)
    for name in ("info", "error", "warning"):
        monkeypatch.setattr(pwb, name, Mock())
    for name, result in (
        ("exists", True),
        ("isRedirectPage", False),
        ("isCategoryRedirect", False),
        ("isDisambig", False),
        ("langlinks", []),
    ):
        monkeypatch.setattr(pwb.Page, name, lambda *a, _v=result, **kw: _v)
    monkeypatch.setattr(iw.Subject, "page_empty_check", lambda *a: False)
    conf = iw.InterwikiBotConfig()
    conf.autonomous = True
    first, second = pwb.Page(en, "Foo"), pwb.Page(en, "Bar")
    with maintenance.capture() as batch:
        for index in (1, 2):
            origin = pwb.Page(zh, f"源{index}")
            s = iw.Subject(origin, conf=conf)
            s.todo.clear()
            for p in (origin, first, second):
                s.done.append(p)
            if index == 1:
                s.check_page(second, Mock())
                assert s.forcedStop
            s.finish()
    assert batch.events == [
        ("interwiki", "源1", "en", "Bar", "Foo"),
        ("interwiki", "源2", "en", "Bar", "Foo"),
    ]
    assert not (tmp_path / "autonomous_problems.dat").exists()


def test_move_issues_are_actionable_and_exclusions_are_separate(monkeypatch):
    from src.scripts import re0_move as mv

    cats = {
        "Shared": ["Disambiguations"],
        "Red": None,
        "Unknown": ["Browse"],
        "Both": ["BD Volumes", "Re:Zero BD"],
    }
    monkeypatch.setattr(mv, "fetch_categories", lambda *a: cats)
    monkeypatch.setattr(pwb, "Site", Mock())
    monkeypatch.setattr(pwb, "warning", Mock())
    bot = Mock(
        generator_completed=True,
        pending=[(Mock(title=Mock(return_value=t)), t) for t in cats],
    )
    with maintenance.capture() as batch:
        mv.MoveBot.teardown(bot)
    bot._do_move.assert_not_called()
    work, exceptions = render("move", batch.events).split("按规则跳过")
    assert "Shared" in exceptions and "消歧义" in exceptions and "Shared" not in work
    assert "Red" in work and "来源缺失" in work
    assert "Unknown" in work and "未命中" in work
    assert "Both" in work and "动画" in work and "小说" in work


def test_gallery_reports_failure_not_explicit_optout(monkeypatch):
    from test_gallery import _FakeZhPage, _run_treat

    with maintenance.capture() as batch:
        for src, en in (
            ("", ""),
            ("[[en:Missing]]", ""),
            ("[[en:New]]", "<gallery>two</gallery>"),
        ):
            _run_treat(monkeypatch, _FakeZhPage(src), en, en_missing=not en)
    assert len(batch.events) == 2
    report = render("gallery_sync", batch.events)
    assert "[[:en:Missing]]" in report and "[[:en:New]]" in report and "分栏" in report


def test_job_exact_scope_and_failure_publication(monkeypatch, wiki):
    site, pages, writes = wiki
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: site)
    job = next(j for j in jobs if j.name == "move")
    cmd = build_cmd(job.cmd)
    assert cmd[1] == "src/jobs/report_job.py"
    target = "User:IchiSanNi/move"
    pages[target] = "旧报告"
    calls = []

    def run(*args):
        calls.append(args)
        add("目标已存在")
        if len(calls) == 1:
            raise ConnectionError("partial")
        if len(calls) == 2:
            return
        maintenance.complete()
        raise SystemExit(9)

    monkeypatch.setattr(runner, "run_script", run)
    with pytest.raises(SystemExit):
        runner.main(["re0_move", "-page:X", "-always"])
    assert not calls
    with pytest.raises(ConnectionError):
        runner.main(cmd[2:])
    with pytest.raises(SystemExit):
        runner.main(cmd[2:])
    assert not writes and pages[target] == "旧报告"
    with pytest.raises(SystemExit) as result:
        runner.main(cmd[2:])
    assert result.value.code == 9
    assert "目标已存在" in pages[target] and len(writes) == 1


def test_quote_snapshot_only_lists_current_blockers_not_text_or_history(tmp_path):
    from src.nekoquote import build, report

    base, live = tmp_path / "lua_base", tmp_path / "lua_live"
    for folder in (base, live):
        folder.mkdir()
        (folder / "2020-01.lua").write_text(
            build.emit_table([{"fields": [("src", '"', "2099-01-01 私密")]}]),
            encoding="utf-8",
        )
    tweets = {
        str(i): {"author": "nezumiironyanko", "text": "待核原文"} for i in range(1, 5)
    }
    tweets["1"]["reply_to"] = "8"
    tweets["8"] = {"author": "other", "text": "隔离提问"}
    records = {
        "1": {"zh_blocked": True},
        "2": {"zh_deleted": True},
        "3": {"zh": "已解决"},
    }
    for key, value in {
        "tweets": tweets,
        "zh": records,
        "zh_blocked": [["99", "隔离提问"], ["77", "历史"]],
    }.items():
        (tmp_path / f"{key}.json").write_text(json.dumps(value), encoding="utf-8")
    with maintenance.capture() as batch:
        report.collect(
            tmp_path, {"empty_ids": ["9"], "unresolved_ids": ["not-private-id"]}
        )
    text = render("nekoquote", batch.events)
    assert "Module:NekoQuote/2020-01" in text and "2099-01" in text
    assert all(f"status/{tid} " in text for tid in (1, 4, 8))
    assert all(f"status/{tid} " not in text for tid in (2, 3, 9, 77, 99))
    assert all(
        t not in text for t in ("私密", "待核原文", "隔离提问", "not-private-id")
    )
    assert "无效" in text and "提问" in text
    assert json.loads((tmp_path / "zh.json").read_text("utf-8")) == records


@pytest.mark.parametrize(
    ("fix", "source", "issue"),
    [
        ("heading", "== Note ==\n内容\n== References ==", "注释"),
        ("heading", "== Notes ==\n内容", None),
        ("heading", "<!--as-is-->\n== Note ==\n<!--/as-is-->\n== 注释 ==", None),
        ("heading", "<nowiki>\n== Notes ==\n</nowiki>\n== 注释 ==", None),
        ("para", "{{Infobox character|age=A|name_ja_romaji=X}}", None),
        ("para", "{{Infobox character|name_ja_romaji=A\nB}}", "name_ja_romaji"),
        ("para", "{{Infobox character\n|name_ja_romaji=X\n}}", None),
        ("para", "{{Infobox anime|name_ja_romaji=X}}", None),
        ("para", "{{Infobox book\n|date_ja=A (Japanese)<br>B (English)\n}}", None),
        ("para", "{{Infobox book|pages_ja=A (Part 1)<br>B (Part 2)}}", None),
        (
            "para",
            "{{Infobox book|date_ja=A (Japanese)<br>B (English)<br>C (English)}}",
            "date_ja",
        ),
        ("para", "<!--as-is-->{{Infobox anime|next=B}}<!--/as-is-->", None),
    ],
)
def test_fix_report_only_flags_active_residue_after_replace(
    monkeypatch, wiki, fix, source, issue
):
    from test_template_cleanup import run_replace_to_editpage

    site, pages, _ = wiki
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: site)
    job = next(j for j in jobs if j.name == "fix:" + fix)

    def run(argv):
        run_replace_to_editpage(monkeypatch, fix, source, "术语:示例")
        maintenance.complete()

    monkeypatch.setattr(runner, "run_script", run)
    runner.main(build_cmd(job.cmd)[2:])
    text = pages["User:IchiSanNi/" + fix]
    if issue:
        assert "术语:示例" in text and issue in text
        assert "内容" not in text and "<br>" not in text
    else:
        assert "（无）" in text
