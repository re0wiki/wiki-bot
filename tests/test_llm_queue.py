"""选页队列：全量刷新、懒更新与失败降级均走真实磁盘（离线）。"""

import json
import os
from types import SimpleNamespace

import pytest
from repo_loader import load_module

lt = load_module("llm_queue", "src/tools/llm_translate.py")
WEEK = 7 * 86400


@pytest.fixture
def queue(tmp_path, monkeypatch):
    path = tmp_path / "queue.json"
    monkeypatch.setattr(lt, "QUEUE", path)
    monkeypatch.setattr(lt, "WORK", tmp_path / "work")
    clock = [1_800_000_000]
    monkeypatch.setattr(lt, "time", SimpleNamespace(time=lambda: clock[0]))
    members = {"旧页": "2020-01-01", "重定向": "2021-01-01"}
    calls = []

    def category_members():
        calls.append("refresh")
        return list(members)

    def evaluate(item):
        calls.append(item["title"])
        if item["title"] == "重定向":
            return "drop"
        item["cold"] = str(clock[0])  # 每个 tick 均触发懒修复

    monkeypatch.setattr(lt, "category_members", category_members)
    monkeypatch.setattr(lt, "_latest_human_revisions", lambda titles: (members, 0))
    monkeypatch.setattr(lt, "scan_markers", lambda titles: {})
    monkeypatch.setattr(lt, "evaluate_candidate", evaluate)
    return path, clock, members, calls


def test_lazy_prepare_cannot_postpone_full_refresh(queue):
    path, clock, members, calls = queue
    lt.cmd_refresh()
    members["新增"] = "2022-01-01"
    for _ in range(7):
        lt.cmd_daily()
        assert calls.count("refresh") == 1 and "新增" not in calls
        assert calls.count("重定向") == 1
        clock[0] += 86400
        os.utime(path, (clock[0], clock[0]))
    lt.cmd_daily()
    assert calls.count("refresh") == 2 and calls.count("新增") == 1
    assert calls.count("旧页") == 8


def test_legacy_queue_survives_failure_and_retries_despite_lazy_write(
    queue, monkeypatch, capsys
):
    path, _, members, calls = queue
    path.write_text('[{"title": "旧页", "cold": "2020-01-01"}]', encoding="utf-8")
    members["新页"] = "2023-01-01"
    with monkeypatch.context() as m:
        m.setattr(lt, "scan_markers", lambda titles: fail_refresh())
        lt.cmd_daily()
        assert "沿用旧队列" in capsys.readouterr().out
        assert calls == ["refresh", "旧页"]
    lt.cmd_daily()
    assert calls.count("refresh") == 2 and "新页" in calls
    lt.cmd_status()
    assert "queue: 2," in capsys.readouterr().out


def fail_refresh():
    raise RuntimeError("刷新中断")


def test_queue_and_success_time_replaced_together(queue, monkeypatch):
    path, clock, members, calls = queue
    lt.cmd_refresh()
    original = path.read_bytes()
    clock[0] += WEEK
    members["新页"] = "2024-01-01"
    with monkeypatch.context() as m:
        m.setattr(os, "replace", lambda *args: fail_refresh())
        with pytest.raises(RuntimeError, match="刷新中断"):
            lt.cmd_refresh()
        assert path.read_bytes() == original
        assert list(path.parent.iterdir()) == [path]
    lt.cmd_daily()
    assert calls.count("refresh") == 3 and "新页" in calls


@pytest.mark.parametrize("old", [None, "invalid", json.dumps([{}])])
def test_failed_first_refresh_never_reports_prepared(queue, monkeypatch, old, capsys):
    path, _, _, calls = queue
    if old is not None:
        path.write_text(old, encoding="utf-8")
    monkeypatch.setattr(lt, "category_members", fail_refresh)
    with pytest.raises(RuntimeError, match="刷新中断"):
        lt.cmd_daily()
    assert not calls and "队列已空" not in capsys.readouterr().out
    assert path.exists() == (old is not None)


def test_empty_refresh_preserves_existing_queue(queue):
    path, _, members, _ = queue
    lt.cmd_refresh()
    before = path.read_bytes()
    members.clear()
    with pytest.raises(RuntimeError, match="有效成员"):
        lt.cmd_refresh()
    assert path.read_bytes() == before


def test_daily_propagates_prepare_failure(queue, monkeypatch):
    def fail_prepare():
        raise SystemExit("备料中断")

    monkeypatch.setattr(lt, "cmd_prepare", fail_prepare)
    with pytest.raises(SystemExit, match="备料中断"):
        lt.cmd_daily()
