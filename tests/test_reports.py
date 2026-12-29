"""只读/正式任务共用的报告提交边界。"""

import json
import os
import re
from collections import Counter
from subprocess import CalledProcessError, CompletedProcess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from repo_loader import load_module

import pywikibot as pwb
from pywikibot import config, maintenance
from pywikibot.cosmetic_changes import CANCEL, CosmeticChangesToolkit
from pywikibot.site import BaseSite
from src.jobs import report_job as runner
from src.jobs import run_job as scheduler
from src.jobs.jobs import jobs
from src.jobs.run_job import build_cmd
from src.reports import add, link, publish, render
from src.scripts import re0_category, re0_tab_sync
from src.tools.series_nav_audit import transcluded_text


def test_scheduled_reports_have_one_owner_and_only_full_jobs_publish():
    from src import reports

    commands = [j for j in jobs if j.name in reports.JOBS]
    assert len(commands) == len(reports.JOBS) == len(set(reports.JOBS.values()))
    assert set(reports.TITLES) == set(reports.JOBS.values()) | {
        "cat_sync",
        "tab_sync",
        "transfer_sync",
        "errors",
        "reports",
    }
    for j in jobs:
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
    detail = text.replace("<noinclude>", "").replace("</noinclude>", "")
    assert "查看维护总览]]\n\n多个中文页" in detail
    assert "是否需要合并。\n\n'''需要人工处理'''（2）\n* 乙\n* 甲" in detail
    assert "多个中文页" not in transcluded_text(text)
    assert "'''词干重定向'''\n\n（无）" not in transcluded_text(render("redirect", []))
    for slug in reports.PARTS:
        parent = render(slug.partition("/")[0], [])
        body = transcluded_text(parent)
        assert "词干重定向" not in body and "（无）" not in body
        assert "{{#if:" + reports.include(slug) in body
        assert f"|{reports.PARTS[slug]}]]'''\n\n" + reports.include(slug) in body
    overview = reports.overview()
    assert "暂无待处理事项。" in overview and "维护任务" not in overview
    for slug in reports.PAGES:
        assert "{{#if:" + reports.include(slug) in overview
        assert "尚无完整报告。" in reports.include(slug)


def test_report_markup_does_not_leave_empty_paragraphs_before_headings():
    from src import reports

    cat = re0_category.build_report(Counter(), [], [], {"Browse"}, {})
    tab = re0_tab_sync.build_report([], [])
    for text in (cat, tab):
        assert "\n\n</noinclude>\n===" not in text
    assert "持续存在的才需人工处理。\n\n（无）" in cat
    assert "\n__NOEDITSECTION__\n\n" not in reports.overview()
    mixed = re0_category.build_report(Counter({"A": 1}), [], ["补映射"], set(), {})
    visible = re.sub(r"<noinclude>.*?</noinclude>", "", mixed, flags=re.DOTALL)
    assert "\n\n\n" not in visible.strip()
    redirect = render("redirect", [("item", reports.MANUAL, "词干问题")])
    assert "}}\n\n{{#if:" not in redirect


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


def test_overview_omits_empty_sections_but_keeps_details_and_active_rows():
    from src import reports
    from src.reports import errors

    for empty in (
        render("image_sync", []),
        errors.render("", "move", 0),
        re0_category.build_report(Counter(), [], [], {"Excluded"}, {}),
        re0_tab_sync.build_report([], []),
    ):
        assert "（无）" in empty and not transcluded_text(empty).strip()
    failure = errors.render("", "move", 1)
    assert "* <code>move</code>：退出码 1" in failure
    failed = transcluded_text(failure)
    assert "退出码 1" in failed and "模拟" not in failed
    cat = re0_category.build_report(
        Counter({"War": 3}), [], ["提示"], {"Excluded"}, {"待归位": ["角色"]}
    )
    work = transcluded_text(cat)
    assert "未映射分类" in work and "War" in work and "待归位" in work
    assert "维护提示" in work and "提示" in work and "Init 覆盖缺失" in work
    for label in ("映射冲突", "来源缺失", "（无）", "持续存在", "不同步"):
        assert label in cat and label not in work
    tab = transcluded_text(re0_tab_sync.build_report([], [("甲", ["原因"])]))
    assert "未覆盖" not in tab and "拆分对应失配" in tab and "** 原因" in tab
    cosmetic = render("cosmetic", [("cosmetic", "示例", "method", "Timeout")])
    assert "下轮重试" in cosmetic and "下轮重试" not in transcluded_text(cosmetic)
    assert reports.BLOCKED in transcluded_text(cosmetic)
    skipped = ("item", reports.EXCLUDED, "例外")
    assert not transcluded_text(render("move", [skipped])).strip()
    mixed = transcluded_text(
        render("move", [skipped, ("item", reports.MANUAL, "冲突")])
    )
    assert "冲突" in mixed and "例外" not in mixed and reports.EXCLUDED not in mixed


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
    monkeypatch.setattr(pwb, "_sites", {})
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


def test_interwiki_review_matches_only_exact_candidates_and_all_direct_links(
    wiki, monkeypatch
):
    from src import reports
    from src.tools.maintenance_links import conflicts

    site, pages, writes = wiki
    site.family.langs = {"zh", "en", "es", "it", "pt-br", "fr"}
    monkeypatch.setattr(pwb, "Site", lambda *a: site)
    name = "术语:大罪魔女"
    target = reports.ROOT + "interwiki"
    case = ("interwiki", name, "en", "Witch#Witches of Sin", "Witch")
    links = "[[it:Streghe del Peccato]][[en:Witch]][[es:Brujas del Pecado]][[pt-br:Bruxas do Pecado]]"
    page = {"title": name, "ns": 0}
    site.simple_request = Mock()
    site.simple_request.return_value.submit.return_value = {"query": {"pages": [page]}}

    def submit(*events):
        reports.submit(
            "interwiki", maintenance.Batch(events=list(events), completed=True)
        )
        return transcluded_text(pages[target]).strip()

    # 新冲突即便与已审条目同页，也不默认忽略或触发额外读站。
    changed = (*case[:-1], "New")
    assert "New" in submit(changed)
    site.simple_request.assert_not_called()
    slot = {"content": links}
    page["revisions"] = [{"revid": 1, "slots": {"main": slot}}]
    assert not submit(case)
    assert "已核对" in pages[target] and name in conflicts(pages[target])
    assert site.simple_request.call_args.kwargs["titles"] == name
    assert not submit(case, case)
    assert len(writes) == 2
    other = ("interwiki", name, "fr", "Witch", "Witch#Witches of Sin")
    work = submit(case, other, ("invalid", name))
    assert "fr 有多个候选" in work and "en 有多个候选" not in work
    assert "无法读取页面" in work and "需要人工处理'''（1）" in work
    page["revisions"][0].update(revid=2)
    slot["content"] = "正文[[:fr:X]]<!--[[fr:Y]]-->" + links
    assert not submit(case)
    for drift in (
        links.replace("en:Witch", "en:Witch#Witches of Sin"),
        links.replace("es:Brujas", "es:Otras"),
        links.replace("[[en:Witch]]", ""),
        links + "[[fr:Ajout]]",
        links + "[[en:Witch]]",
    ):
        slot["content"] = drift
        assert "en 有多个候选" in submit(case)
    del page["revisions"]
    page["missing"] = True
    assert "en 有多个候选" in submit(case)
    before = len(writes)
    site.simple_request.return_value.submit.return_value = {"query": {"pages": []}}
    with pytest.raises(ValueError, match="响应标题"):
        submit(case)
    assert len(writes) == before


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


def test_job_failure_is_separate_from_scan_and_clears_per_job(monkeypatch, wiki):
    from src.nekoquote.fxtwitter import TIMELINE_URL

    site, pages, writes = wiki
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: site)
    target = "User:IchiSanNi/errors"
    quote = "User:IchiSanNi/nekoquote"
    pages[quote] = "上次完整检查"
    commands = {job.name: job.cmd for job in jobs}
    failing = {"re0_nekoquote", "touch"}

    def script(argv):
        if argv[0] == "touch":
            assert not maintenance.active()
            if "touch" in failing:
                raise RuntimeError("私密 [[Category:错误]]")
            return
        if "re0_nekoquote" in failing:
            response = requests.Response()
            response.status_code = 500
            response.url = TIMELINE_URL + "?cursor=私密"
            response.raise_for_status()
        maintenance.complete()

    def launch(cmd, *, env, **kwargs):
        with monkeypatch.context() as mp:
            mp.setattr(os, "environ", env.copy())
            try:
                runner.main(cmd[2:])
            except (requests.HTTPError, RuntimeError) as exc:
                raise CalledProcessError(1, cmd, stderr=str(exc)) from exc
        return CompletedProcess(cmd, 0)

    monkeypatch.setattr(runner, "run_script", script)
    monkeypatch.setattr(scheduler, "run", launch)
    for name in ("nekoquote", "nekoquote", "touch"):
        with pytest.raises(CalledProcessError) as exc:
            scheduler.run_job(commands[name])
        assert exc.value.returncode == 1
    assert pages[quote] == "上次完整检查"
    assert [title for title, _ in writes] == [target, target]
    text = pages[target]
    assert "nekoquote" in text and "FxTwitter" in text and "HTTP 500" in text
    assert "touch" in text and "RuntimeError" in text and "退出码 1" in text
    assert all(x not in text for x in ("私密", "https://", "[[Category:", "Traceback"))

    failing.clear()
    scheduler.run_job(commands["touch"])
    assert "touch" not in pages[target] and "HTTP 500" in pages[target]
    scheduler.run_job(commands["nekoquote"])
    assert "（无）" in pages[target] and "nekoquote" not in pages[target]
    assert "（无）" in pages[quote]


def test_image_cdn_challenge_stays_until_image_succeeds(monkeypatch, wiki):
    site, pages, writes = wiki
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: site)
    target = "User:IchiSanNi/errors"
    snapshot = "User:IchiSanNi/image_sync"
    pages[snapshot] = "上次完整检查"
    commands = {job.name: job.cmd for job in jobs}
    monkeypatch.setattr(scheduler, "run", Mock(side_effect=CalledProcessError(75, [])))
    for name in ("image", "image", "touch"):
        with pytest.raises(CalledProcessError) as exc:
            scheduler.run_job(commands[name])
        assert exc.value.returncode == 75
    assert [title for title, _ in writes] == [target, target]
    assert pages[snapshot] == "上次完整检查"
    assert (
        "<code>image</code>：图片同步未完成：CDN 要求验证，下一轮重新比对"
        in pages[target]
    )
    assert "<code>touch</code>：退出码 75" in pages[target]

    monkeypatch.setattr(scheduler, "run", Mock(return_value=CompletedProcess([], 0)))
    scheduler.run_job(commands["image"], simulate=True)
    assert len(writes) == 2
    scheduler.run_job(commands["image"])
    assert "CDN" not in pages[target] and "image" not in pages[target]
    assert "<code>touch</code>：退出码 75" in pages[target]


def test_exit_only_failure_simulation_interruption_and_report_outage(
    monkeypatch, wiki, caplog
):
    site, pages, writes = wiki
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: site)
    target = "User:IchiSanNi/errors"
    commands = {job.name: job.cmd for job in jobs}

    def fail(name, code, simulate=False):
        error = CalledProcessError(code, ["私密参数"], stderr="私密日志")
        monkeypatch.setattr(scheduler, "run", Mock(side_effect=error))
        with pytest.raises(CalledProcessError) as exc:
            scheduler.run_job(commands[name], simulate)
        assert exc.value is error

    release = Mock()
    monkeypatch.setattr(pwb, "stopme", release)
    fail("move", 130)
    fail("move", -2)
    fail("move", 0xC000013A)
    fail("touch", 1, simulate=True)
    fail("image", 75, simulate=True)
    assert not writes
    release.assert_not_called()
    fail("touch", 75)
    release.assert_called_once()
    assert "touch" in pages[target] and "退出码 75" in pages[target]
    assert "私密" not in pages[target]
    monkeypatch.setattr(scheduler, "run", Mock(return_value=CompletedProcess([], 0)))
    scheduler.run_job(commands["touch"], simulate=True)
    assert len(writes) == 1
    monkeypatch.setattr(pwb, "Site", Mock(side_effect=ConnectionError("unavailable")))
    fail("move", 9)
    assert "报告" in caplog.text and "move" in caplog.text
    assert len(writes) == 1
    assert release.call_count == 2


def test_launch_error_and_unrecognized_existing_failure(monkeypatch, wiki, caplog):
    site, pages, writes = wiki
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: site)
    target = "User:IchiSanNi/errors"
    cmd = next(job.cmd for job in jobs if job.name == "fix:translation")
    monkeypatch.setattr(scheduler, "run", Mock(side_effect=OSError("私密路径")))
    with pytest.raises(OSError, match="私密路径"):
        scheduler.run_job(cmd)
    assert "fix:translation" in pages[target] and "启动失败" in pages[target]
    assert "私密" not in pages[target]
    pages[target] += "\n* [[Category:不应转发]]"
    monkeypatch.setattr(scheduler, "run", Mock(return_value=CompletedProcess([], 0)))
    scheduler.run_job(cmd)
    assert len(writes) == 1 and "无法识别任务失败记录" in caplog.text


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
