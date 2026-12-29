"""src/tools/recent_changes_watchdog.py 的纯函数测试（不触碰 wiki）。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from filelock import FileLock
from repo_loader import load_module

wd = load_module("rc_watchdog", "src/tools/recent_changes_watchdog.py")


def test_state_file_at_repo_root():
    """脚本在 src/tools/ 下，STATE_FILE 必须解析到仓库根的 .cache/——
    曾因目录分层重构少退一级，水位线写到 src/scripts/.cache/ 导致断档。"""
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    assert wd.STATE_FILE == os.path.join(repo_root, ".cache", "rc_watchdog.json")


def _change(rcid, user, title, revid, old_revid, type_="edit"):
    return {
        "rcid": rcid,
        "user": user,
        "title": title,
        "revid": revid,
        "old_revid": old_revid,
        "type": type_,
    }


def test_group_consecutive_merges_adjacent():
    changes = [
        _change(1, "A", "页1", 10, 9),
        _change(2, "A", "页1", 11, 10),
        _change(3, "A", "页1", 12, 11),
    ]
    groups = wd.group_consecutive(changes)
    assert len(groups) == 1
    assert groups[0]["from_rev"] == 9
    assert groups[0]["to_rev"] == 12
    assert groups[0]["rcids"] == [1, 2, 3]


def test_group_consecutive_splits_on_revision_gap():
    """被过滤编辑夹在中间时不得用合并 diff 掩盖该修订。"""
    changes = [
        _change(1, "A", "页1", 10, 9),
        _change(2, "A", "页1", 12, 11),
    ]
    groups = wd.group_consecutive(changes)
    assert len(groups) == 2
    assert [(g["from_rev"], g["to_rev"]) for g in groups] == [(9, 10), (11, 12)]


def test_group_consecutive_splits_on_interleaving():
    """中间隔着他人编辑时必须拆组，否则合并区间会藏进他人改动。"""
    changes = [
        _change(1, "A", "页1", 10, 9),
        _change(2, "B", "页1", 11, 10),
        _change(3, "A", "页1", 12, 11),
    ]
    groups = wd.group_consecutive(changes)
    assert len(groups) == 3
    assert [g["user"] for g in groups] == ["A", "B", "A"]


def test_group_consecutive_new_page_detection():
    assert wd.group_consecutive([_change(1, "A", "页1", 10, 0, "new")])[0]["is_new"]
    assert wd.group_consecutive([_change(1, "A", "页1", 10, 0)])[0]["is_new"]
    assert not wd.group_consecutive([_change(1, "A", "页1", 10, 9)])[0]["is_new"]


def test_parse_diff_multivalue_class_and_inline_marks():
    """td class 是多值（diff-addedline diff-side-added），ins/del 转 ⟦⟧/〔〕。"""
    body = (
        '<td class="diff-deletedline diff-side-deleted">旧〔x〕文本</td>'
        '<td class="diff-addedline diff-side-added">新<ins>增</ins>文本</td>'
        '<td class="diff-context">不变</td>'
    )
    lines = wd.parse_diff(body)
    assert ("-", "旧〔x〕文本") in lines
    assert ("+", "新⟦增⟧文本") in lines
    assert all("不变" not in v for _, v in lines)


def test_diff_preserves_whitespace_and_attribute_order():
    body = (
        '<td class="diff-deletedline"><div> abc </div></td>'
        "<td data-x='1' class='other diff-addedline'><div>abc</div></td>"
        '<td class="diff-addedline" lang="zh"><div><br /></div></td>'
        '<td class="diff-deletedline"><del>&lt;x&gt;</del></td>'
    )
    assert wd.parse_diff(body) == [
        ("-", " abc "),
        ("+", "abc"),
        ("+", ""),
        ("-", "〔<x>〕"),
    ]


def test_partial_diff_fails_closed(poll, monkeypatch):
    path, _, _ = poll
    before = path.read_bytes()
    api = wd._get
    body = '<td class="diff-addedline">正常</td><td class="diff-deletedline">截断'
    monkeypatch.setattr(
        wd,
        "_get",
        lambda p: {"compare": {"body": body}} if p["action"] == "compare" else api(p),
    )
    with pytest.raises(RuntimeError):
        wd.main()
    assert path.read_bytes() == before


def test_new_page_includes_blank_lines(monkeypatch):
    rev = {"slots": {"main": {"content": "\n a\n\nb"}}}
    monkeypatch.setattr(
        wd, "_get", lambda _: {"query": {"pages": [{"revisions": [rev]}]}}
    )
    assert wd.fetch_group_lines({"is_new": True, "to_rev": 1}) == [
        "+ ",
        "+  a",
        "+ ",
        "+ b",
    ]


def test_long_retry_after_stops_without_resending(monkeypatch):
    import time
    from unittest.mock import Mock

    from src import wiki_http

    monkeypatch.setattr(wiki_http, "_resume_after", 0.0)
    response = Mock(status_code=429, headers={"Retry-After": "3600"})
    get = Mock(return_value=response)
    monkeypatch.setattr(wd.requests, "get", get)
    monkeypatch.setattr(time, "sleep", Mock())
    with pytest.raises(RuntimeError, match="Retry-After"):
        wd._get({})
    assert get.call_count == 1


def test_fetch_new_changes_accepts_reached_waterline(monkeypatch):
    change = _change(100, "A", "页1", 10, 9)
    change["ns"] = 0
    monkeypatch.setattr(
        wd,
        "_get",
        lambda params: {
            "query": {
                "recentchanges": [
                    {**change, "rcid": 102, "revid": 12, "old_revid": 11},
                    change,
                ]
            }
        },
    )
    assert len(wd.fetch_new_changes(100)) == 2


def test_main_refuses_to_advance_when_waterline_not_reached(tmp_path, monkeypatch):
    state_file = tmp_path / "rc_watchdog.json"
    original = {"last_rcid": 100, "last_run": 123}
    state_file.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(wd, "STATE_FILE", str(state_file))
    change = {
        **_change(101, "A", "页1", 11, 10),
        "ns": 0,
        "bot": False,
        "newlen": 20,
        "oldlen": 10,
        "timestamp": "2026-01-01T00:00:00Z",
        "comment": "",
    }
    monkeypatch.setattr(
        wd, "_get", lambda params: {"query": {"recentchanges": [change]}}
    )
    with pytest.raises(RuntimeError, match="旧水位线"):
        wd.main()
    assert json.loads(state_file.read_text(encoding="utf-8")) == original


@pytest.fixture
def poll(tmp_path, monkeypatch):
    path = tmp_path / "rc_watchdog.json"
    path.write_text('{"last_rcid": 100, "last_run": 123}', encoding="utf-8")
    monkeypatch.setattr(wd, "STATE_FILE", str(path))
    changes = [
        _change(100, "A", "甲", 10, 9),
        _change(101, "A", "甲", 11, 10),
        _change(102, "A", "甲", 12, 11),
        _change(103, "B", "乙", 13, 0, "new"),
        _change(104, "NiSanIchi", "丙", 14, 9),
        _change(105, "IchiSanNi", "丁", 15, 9),
        {**_change(106, "C", "戊", 16, 9), "bot": True},
        {**_change(107, "D", "己", 17, 9), "ns": 2},
    ]
    calls = []

    def api(params):
        if params.get("list") == "recentchanges":
            return {
                "query": {
                    "recentchanges": [
                        {**c, "timestamp": "2026-01-02T00:00:00Z"}
                        for c in reversed(changes)
                    ]
                }
            }
        if params.get("action") == "compare":
            calls.append((params["fromrev"], params["torev"]))
            return {"compare": {"body": '<td class="diff-addedline">新增</td>'}}
        assert params["revids"] == 13
        calls.append(13)
        rev = {"slots": {"main": {"content": "新页全文"}}}
        return {"query": {"pages": [{"revisions": [rev]}]}}

    monkeypatch.setattr(wd, "_get", api)
    return path, calls, changes


def test_rollback_summary_never_exempts_a_diff(poll, monkeypatch, capsys):
    path, _, changes = poll
    changes[1]["comment"] = changes[3]["comment"] = "已还原：撤销"
    monkeypatch.setattr(
        wd,
        "fetch_group_lines",
        lambda g: ["+ 已恢复正文" if g["title"] == "甲" else "+ [[损坏的链接"],
    )
    wd.main()
    out = capsys.readouterr().out
    assert "+ 已恢复正文" in out and "+ [[损坏的链接" in out
    assert "摘要不能证明回退" in out
    groups = json.loads(path.read_bytes())["groups"]
    assert groups["101"]["review"] == groups["103"]["review"] == "pending"
    wd.main(["ok", "101"])
    wd.main(["issue", "103", "链接未闭合"])
    groups = json.loads(path.read_bytes())["groups"]
    assert groups["101"]["delivery"] == "none"
    assert groups["103"]["delivery"] == "ready"


def test_interruption_replays_open_groups_without_regrouping(poll, capsys):
    path, calls, changes = poll
    wd.main()
    assert json.loads(path.read_bytes())["last_rcid"] == 107
    assert calls == [(10, 12), 13, (9, 14)]
    capsys.readouterr()  # agent 在确认任何组前中断
    wd.main()
    assert "MERGED_DIFFS count=3" in capsys.readouterr().out
    wd.main(["ok", "103", "104"])
    changes.append(_change(108, "A", "甲", 18, 12))
    calls.clear()
    wd.main()
    assert calls == [(10, 12), (12, 18)]
    wd.main(["ok", "101", "108"])
    wd.main()
    assert capsys.readouterr().out.splitlines()[-1] == '{"wakeAgent": false}'


def test_budget_requires_successful_full_fetch(poll, monkeypatch, capsys):
    path, calls, _ = poll
    monkeypatch.setattr(wd, "MAX_TOTAL_LINES", 1)
    wd.main()
    assert calls == [(10, 12)]
    assert "未拉取" in capsys.readouterr().out
    before = path.read_bytes()
    with pytest.raises(ValueError, match="补拉"):
        wd.main(["ok", "101", "103"])
    with monkeypatch.context() as m:
        m.setattr(wd, "_get", lambda params: {"error": {"info": "failed"}})
        with pytest.raises((KeyError, RuntimeError)):
            wd.main(["show", "103"])
    assert path.read_bytes() == before
    wd.main(["show", "103"])
    assert "新页全文" in capsys.readouterr().out
    wd.main(["ok", "101", "103"])
    wd.main()
    assert "MERGED_DIFFS count=1" in capsys.readouterr().out


def test_truncation_needs_full_review(poll, monkeypatch, capsys):
    lines = [f"+ 行{i}" for i in range(wd.MAX_GROUP_LINES + 1)]
    monkeypatch.setattr(wd, "fetch_group_lines", lambda group: lines)
    wd.main()
    assert "TRUNCATED" in capsys.readouterr().out
    with pytest.raises(ValueError, match="补拉"):
        wd.main(["issue", "101", "语法损坏"])
    wd.main(["show", "101"])
    assert "行165" in capsys.readouterr().out
    wd.main(["issue", "101", "语法损坏"])


def test_delivery_is_separate_and_unknown_is_not_retried(poll, capsys):
    path, calls, _ = poll
    wd.main()
    wd.main(["ok", "101"])
    wd.main(["issue", "103", "语法损坏"])
    wd.main(["issue", "104", "仅本地说明"])
    capsys.readouterr()
    calls.clear()
    wd.main()  # 判定后、生成报告前中断
    out = capsys.readouterr().out
    assert "语法损坏" in out and "ready" in out and not calls
    with pytest.raises(ValueError):
        wd.main(["begin", "103", "104"])  # NiSanIchi 不能进报告
    wd.main(["begin", "103"])
    closed = json.loads(path.read_bytes())["groups"]
    assert closed["104"]["delivery"] == "local"
    assert closed["103"]["delivery"] == "unknown"
    attempt = closed["103"]["attempt"]
    report = (path.parent / "rc_reports" / f"{attempt}.md").read_text(encoding="utf-8")
    assert "语法损坏" in report and "仅本地说明" not in report
    assert "NiSanIchi" not in report and "乙" in report
    capsys.readouterr()
    wd.main()  # 发送后、收到回执前中断：不应重审或重新投递
    assert "unknown" in capsys.readouterr().out and not calls
    with pytest.raises(ValueError):
        wd.main(["begin", "103"])
    wd.main(["failed", attempt, "已核实未发出"])
    wd.main()
    assert "failed" in capsys.readouterr().out
    wd.main(["begin", "103"])
    retry = json.loads(path.read_bytes())["groups"]["103"]["attempt"]
    assert retry != attempt
    with pytest.raises(ValueError):
        wd.main(["sent", attempt, "迟到回执"])
    wd.main(["sent", retry, "channel/message"])
    with pytest.raises(ValueError):
        wd.main(["begin", "103"])
    wd.main(["status", "103"])
    assert "channel/message" in capsys.readouterr().out
    wd.main()
    assert capsys.readouterr().out.splitlines()[-1] == '{"wakeAgent": false}'
    assert not calls


def test_compare_error_does_not_advance_waterline(poll, monkeypatch):
    path, _, _ = poll
    before = path.read_bytes()
    api = wd._get
    monkeypatch.setattr(
        wd,
        "_get",
        lambda p: {"error": {"info": "failed"}} if "fromrev" in p else api(p),
    )
    with pytest.raises((KeyError, RuntimeError)):
        wd.main()
    assert path.read_bytes() == before


def test_seed_and_filtered_only_preserve_gate(poll, capsys, monkeypatch):
    path, calls, changes = poll
    path = path.parent / ".cache" / path.name
    monkeypatch.setattr(wd, "STATE_FILE", str(path))
    wd.main()
    assert json.loads(path.read_bytes())["last_rcid"] == 107
    changes.append(_change(108, "IchiSanNi", "甲", 108, 12))
    wd.main()
    assert json.loads(path.read_bytes())["last_rcid"] == 108
    assert not calls
    assert capsys.readouterr().out.splitlines()[-1] == '{"wakeAgent": false}'


def test_state_replace_failure_keeps_old_range(poll, monkeypatch):
    path, _, _ = poll
    before = path.read_bytes()

    def fail_replace(src, dst):
        assert Path(dst) == path
        raise OSError("state write failed")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="state write failed"):
        wd.main()
    assert path.read_bytes() == before


def test_stale_fetch_cannot_reopen_reviewed_groups(poll, capsys):
    path, _, changes = poll
    wd.main()
    wd.main(["ok", "101", "103", "104"])
    capsys.readouterr()
    fresh = changes.copy()
    changes[:] = changes[:1]
    wd.main()
    assert json.loads(path.read_bytes())["last_rcid"] == 107
    changes[:] = fresh
    wd.main()
    assert capsys.readouterr().out.splitlines()[-1] == '{"wakeAgent": false}'


def test_report_generation_failure_keeps_ready_groups(poll, monkeypatch):
    path, _, _ = poll
    wd.main()
    wd.main(["issue", "101", "问题一"])
    wd.main(["issue", "103", "问题二"])
    before = path.read_bytes()
    with monkeypatch.context() as m:
        m.setattr(wd, "uuid4", lambda: SimpleNamespace(hex="occupied"))
        reports = path.parent / "rc_reports"
        reports.mkdir()
        (reports / "occupied.md").touch()
        with pytest.raises(FileExistsError):
            wd.main(["begin", "101", "103"])
    assert path.read_bytes() == before
    wd.main(["begin", "101", "103"])
    attempt = json.loads(path.read_bytes())["groups"]["101"]["attempt"]
    wd.main(["sent", attempt, "已核对频道消息"])
    groups = json.loads(path.read_bytes())["groups"]
    assert all(groups[k]["delivery"] == "sent" for k in ("101", "103"))
    assert groups["104"]["review"] == "pending"


def test_poll_survives_output_interruption(poll, monkeypatch, capsys):
    def broken_pipe(*args, **kwargs):
        raise BrokenPipeError

    with monkeypatch.context() as m:
        m.setattr("builtins.print", broken_pipe)
        with pytest.raises(BrokenPipeError):
            wd.main()
    wd.main()
    output = capsys.readouterr().out
    assert "NEW_CHANGES count=4" in output
    assert "MERGED_DIFFS count=3" in output
    assert "## 投递与恢复" in output


def test_concurrent_claim_is_rejected_without_advancing(poll):
    path, _, _ = poll
    wd.main()
    wd.main(["issue", "101", "待发"])
    before = path.read_bytes()
    with FileLock(path.with_suffix(".lock"), timeout=0):
        child = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys; from src.tools import recent_changes_watchdog as wd; "
                    "wd.STATE_FILE = sys.argv[1]; wd.main(['begin', '101'])"
                ),
                str(path),
            ],
            cwd=wd.REPO_ROOT,
            capture_output=True,
            check=False,
            timeout=20,
        )
    assert child.returncode != 0 and b"Timeout:" in child.stderr
    assert path.read_bytes() == before
    assert not (path.parent / "rc_reports").exists()
    wd.main(["begin", "101"])
    assert json.loads(path.read_bytes())["groups"]["101"]["delivery"] == "unknown"
