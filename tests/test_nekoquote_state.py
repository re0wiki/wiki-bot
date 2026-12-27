"""NekoQuote 入库后全链失败的重试语义（离线）。"""

import json
import os
import runpy
import sys
import threading
from datetime import datetime
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace

import pytest

import pywikibot as pwb
from pywikibot import maintenance
from pywikibot.exceptions import EditConflictError

sys.path.insert(0, str(Path(__file__).parents[1]))
import src.nekoquote as pkg
import src.scripts.re0_nekoquote as auto
from src.jobs import run_job
from src.jobs.jobs import jobs
from src.nekoquote import (
    bootstrap,
    build,
    chain,
    deploy,
    fxtwitter,
    merge,
    resume,
    translate,
    verify_rt,
)
from src.nekoquote import state as nq_state


def _stub_chain(monkeypatch, run):
    """替身仅在模拟部署成功后生成可按 src 核对的已发布快照。"""

    def publish():
        run()
        root = auto.PENDING.parent
        live = root / "lua_live"
        live.mkdir(exist_ok=True)
        ids = json.loads((root / "tweets.json").read_bytes())
        rows = [
            {
                "fields": [
                    ("src", '"', f"https://twitter.com/nezumiironyanko/status/{tid}")
                ]
            }
            for tid in ids
        ]
        (live / "2010-11.lua").write_text(build.emit_table(rows), encoding="utf-8")

    monkeypatch.setattr(auto, "run_chain", publish)


@pytest.mark.parametrize("loop", [False, True])
@pytest.mark.parametrize("case", ["bootstrap", "new", "pending"])
def test_simulation_isolates_sync_and_preserves_next_run(
    tmp_path, monkeypatch, loop, case
):
    data = tmp_path / "data"
    state = data / "sync_state.json"
    pending = data / "chain_pending.json"
    tweets = data / "tweets.json"
    calls = []

    def init():
        data.mkdir(exist_ok=True)
        (data / "lua_base.complete").touch()
        tweets.write_text("{}", encoding="utf-8")

    if case != "bootstrap":
        init()
        nq_state.write_json(state, {"source": auto.SOURCE, "last_original_id": "100"})
    if case == "pending":
        pending.touch()
        nq_state.write_json(tweets, {"200": {"text": "已入库"}})

    def snapshot():
        return {p: p.read_bytes() if p.is_file() else None for p in data.rglob("*")}

    def fetch(session, *, stop_id, stop_before, **_kwargs):
        calls.append((stop_id, stop_before))
        return ({"200": "新推"} if case == "new" else {}), "200"

    monkeypatch.setattr(auto, "DATA", data)
    monkeypatch.setattr(auto, "STATE", state)
    monkeypatch.setattr(auto, "PENDING", pending)
    monkeypatch.setattr(bootstrap, "needed", lambda: not tweets.exists())
    monkeypatch.setattr(bootstrap, "run", init)
    monkeypatch.setattr(auto, "latest_original_id", lambda session: "200")
    monkeypatch.setattr(auto, "fetch_quotes", fetch)
    _stub_chain(monkeypatch, lambda: calls.append("chain"))
    monkeypatch.setattr(auto.pwb, "_sites", {})  # 子进程不继承其他测试创建的 Site
    monkeypatch.setattr(auto.pwb, "Site", lambda: None)
    monkeypatch.setattr(auto.pwb.bot, "writeToCommandLogFile", lambda: None)
    monkeypatch.setattr(auto.pwb.bot, "init_handlers", lambda: None)
    monkeypatch.setattr(auto.pwb, "info", lambda *a: None)
    selected = [job for job in jobs if job.name == "nekoquote"]
    assert len(selected) == 1
    monkeypatch.setattr("src.jobs.jobs.jobs", selected)
    commands = []

    def launch(cmd, **kwargs):
        commands.append(cmd[2:])
        monkeypatch.setattr(auto.pwb, "argvu", cmd[2:])
        monkeypatch.setattr(auto.config, "simulate", False)
        auto.main()  # 真实 handle_args 解析 run_job 给子进程的参数
        return CompletedProcess(cmd, 0)

    def stop_after_cycle(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(run_job, "run", launch)
    results = []
    monkeypatch.setattr("src.reports.errors.record", lambda *args: results.append(args))
    monkeypatch.setattr("time.sleep", stop_after_cycle)
    entry = str(auto.ROOT / "main.py")
    before = snapshot()
    monkeypatch.setattr(sys, "argv", [entry, "-s"] + ([] if loop else ["nekoquote"]))
    if loop:
        with pytest.raises(SystemExit) as exc:
            runpy.run_path(entry, run_name="__main__")
        assert exc.value.code == 130
    else:
        runpy.run_path(entry, run_name="__main__")
    assert commands == [["re0_nekoquote", "-simulate"]]
    assert not results
    assert calls == [] and snapshot() == before
    assert data.exists() == (case != "bootstrap")

    monkeypatch.setattr(sys, "argv", [entry, "nekoquote"])
    runpy.run_path(entry, run_name="__main__")
    assert results == [("nekoquote", 0, "")]
    assert calls == (
        [("200", None)] if case == "bootstrap" else [("100", None), "chain"]
    )
    assert json.loads(state.read_text(encoding="utf-8"))["last_original_id"] == "200"
    assert not pending.exists()
    stored = json.loads(tweets.read_text(encoding="utf-8"))
    if case == "bootstrap":
        assert stored == {}
    else:
        assert stored["200"]["text"] == ("新推" if case == "new" else "已入库")


def test_auto_retries_pending_chain_before_advancing(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    state = data / "sync_state.json"
    initial = {"source": "fxtwitter_v2", "last_original_id": "100"}
    state.write_text(json.dumps(initial), encoding="utf-8")
    (data / "tweets.json").write_text("{}", encoding="utf-8")
    pending = data / "chain_pending.json"

    monkeypatch.setattr(auto, "DATA", data)
    monkeypatch.setattr(auto, "STATE", state)
    monkeypatch.setattr(auto, "PENDING", pending, raising=False)
    monkeypatch.setattr(auto.bootstrap, "needed", lambda: False)
    monkeypatch.setattr(auto, "script_args", lambda: False)
    monkeypatch.setattr(auto.pwb, "info", lambda *args: None)

    def fetch_quotes(session, *, stop_id=None, stop_before=None, **_kwargs):
        assert stop_id == "100"
        assert stop_before is None
        return {"200": "日文"}, "200"

    monkeypatch.setattr(auto, "fetch_quotes", fetch_quotes)
    calls = []

    def fail_chain():
        calls.append("fail")
        raise SystemExit("injected chain failure")

    _stub_chain(monkeypatch, fail_chain)
    with pytest.raises(SystemExit, match="injected"):
        auto.main()
    assert json.loads(state.read_text(encoding="utf-8")) == initial
    assert pending.exists()

    _stub_chain(monkeypatch, lambda: calls.append("success"))
    auto.main()
    assert calls == ["fail", "success"]
    assert json.loads(state.read_text(encoding="utf-8")) == {
        "source": "fxtwitter_v2",
        "last_original_id": "200",
    }
    assert not pending.exists()


def test_fetch_failure_preserves_state(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    state = data / "sync_state.json"
    initial = {"source": "fxtwitter_v2", "last_original_id": "100"}
    state.write_text(json.dumps(initial), encoding="utf-8")
    (data / "tweets.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(auto, "DATA", data)
    monkeypatch.setattr(auto, "STATE", state)
    monkeypatch.setattr(auto, "PENDING", data / "chain_pending.json", raising=False)
    monkeypatch.setattr(auto.bootstrap, "needed", lambda: False)
    monkeypatch.setattr(auto, "script_args", lambda: False)
    monkeypatch.setattr(auto.pwb, "info", lambda *args: None)
    calls = []
    _stub_chain(monkeypatch, lambda: calls.append("chain"))

    def fetch_quotes(session, *, stop_id=None, stop_before=None, **_kwargs):
        raise RuntimeError("injected network failure")

    monkeypatch.setattr(auto, "fetch_quotes", fetch_quotes)
    with pytest.raises(RuntimeError, match="injected network failure"):
        auto.main()

    assert calls == []
    assert json.loads(state.read_text(encoding="utf-8")) == initial
    assert not (data / "chain_pending.json").exists()


def test_fbk_state_migrates_with_backfill(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    state = data / "sync_state.json"
    state.write_text(json.dumps({"last_id": "discord-watermark"}), encoding="utf-8")
    (data / "tweets.json").write_text('{"300": {"text": "已收"}}', encoding="utf-8")

    monkeypatch.setattr(auto, "DATA", data)
    monkeypatch.setattr(auto, "STATE", state)
    monkeypatch.setattr(auto, "PENDING", data / "chain_pending.json", raising=False)
    monkeypatch.setattr(auto.bootstrap, "needed", lambda: False)
    monkeypatch.setattr(auto, "script_args", lambda: False)
    monkeypatch.setattr(auto.pwb, "info", lambda *args: None)
    calls = []
    _stub_chain(monkeypatch, lambda: calls.append("chain"))

    fetch_calls = []

    def fetch_quotes(session, *, stop_id=None, stop_before=None, **_kwargs):
        fetch_calls.append((stop_id, stop_before))
        if len(fetch_calls) == 1:
            assert stop_id is None
            assert stop_before == auto.MIGRATION_SINCE
        else:
            assert stop_id == "300"
            assert stop_before is None
        return {"300": "不应覆盖", "200": "新推"}, "300"

    monkeypatch.setattr(auto, "fetch_quotes", fetch_quotes)
    auto.main()
    auto.main()

    assert fetch_calls == [(None, auto.MIGRATION_SINCE), ("300", None)]
    assert calls == ["chain"]
    assert json.loads(state.read_text(encoding="utf-8")) == {
        "source": "fxtwitter_v2",
        "last_original_id": "300",
    }
    tweets = json.loads((data / "tweets.json").read_text(encoding="utf-8"))
    assert tweets["300"]["text"] == "已收"
    assert tweets["200"] == {
        "text": "新推",
        "author": "nezumiironyanko",
        "src": "fxtwitter_v2",
    }


def test_bootstrap_seeds_latest_original_without_backfill(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    state = data / "sync_state.json"
    (data / "tweets.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(auto, "DATA", data)
    monkeypatch.setattr(auto, "STATE", state)
    monkeypatch.setattr(auto, "PENDING", data / "chain_pending.json", raising=False)
    monkeypatch.setattr(auto.bootstrap, "needed", lambda: True)
    calls = []
    monkeypatch.setattr(auto.bootstrap, "run", lambda: calls.append("bootstrap"))
    _stub_chain(monkeypatch, lambda: calls.append("chain"))
    monkeypatch.setattr(auto, "script_args", lambda: False)
    monkeypatch.setattr(auto.pwb, "info", lambda *args: None)
    monkeypatch.setattr(auto, "latest_original_id", lambda session: "900")

    def fetch_quotes(session, *, stop_id=None, stop_before=None, **_kwargs):
        assert stop_id == "900"
        assert stop_before is None
        return {}, "900"

    monkeypatch.setattr(auto, "fetch_quotes", fetch_quotes)
    auto.main()

    assert calls == ["bootstrap"]
    assert json.loads(state.read_text(encoding="utf-8")) == {
        "source": "fxtwitter_v2",
        "last_original_id": "900",
    }
    assert json.loads((data / "tweets.json").read_text(encoding="utf-8")) == {}


def test_bootstrap_seed_retries_while_state_is_missing(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    state = data / "sync_state.json"
    (data / "tweets.json").write_text("{}", encoding="utf-8")
    complete = {"value": False}

    monkeypatch.setattr(auto, "DATA", data)
    monkeypatch.setattr(auto, "STATE", state)
    monkeypatch.setattr(auto, "PENDING", data / "chain_pending.json", raising=False)
    monkeypatch.setattr(auto.bootstrap, "needed", lambda: not complete["value"])
    calls = []

    def bootstrap_run():
        complete["value"] = True
        calls.append("bootstrap")

    def latest_original_id(session):
        calls.append("latest")
        if calls.count("latest") == 1:
            raise RuntimeError("injected seed failure")
        return "900"

    monkeypatch.setattr(auto.bootstrap, "run", bootstrap_run)
    monkeypatch.setattr(auto, "latest_original_id", latest_original_id)
    _stub_chain(monkeypatch, lambda: calls.append("chain"))
    monkeypatch.setattr(auto, "script_args", lambda: False)
    monkeypatch.setattr(auto.pwb, "info", lambda *args: None)

    def fetch_quotes(session, *, stop_id=None, stop_before=None, **_kwargs):
        assert stop_id == "900"
        assert stop_before is None
        return {}, "900"

    monkeypatch.setattr(auto, "fetch_quotes", fetch_quotes)
    with pytest.raises(RuntimeError, match="injected seed failure"):
        auto.main()
    assert not state.exists()

    auto.main()

    assert calls == ["bootstrap", "latest", "latest"]
    assert json.loads(state.read_text(encoding="utf-8")) == {
        "source": "fxtwitter_v2",
        "last_original_id": "900",
    }


def test_manual_merge_retries_pending_chain(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "tweets.json").write_text("{}", encoding="utf-8")
    export = tmp_path / "export"
    export.mkdir()
    (export / "messages.json").write_text("[]", encoding="utf-8")
    pending = data / "chain_pending.json"

    monkeypatch.setattr(merge, "DATA", data)
    monkeypatch.setattr(merge, "PENDING", pending, raising=False)
    monkeypatch.setattr(merge, "extract", lambda msgs: {"200": "日文"})
    monkeypatch.setattr(sys, "argv", ["merge", str(export)])

    calls = []

    def fail_chain():
        calls.append("fail")
        raise SystemExit("injected chain failure")

    monkeypatch.setattr(merge, "run_chain", fail_chain)
    with pytest.raises(SystemExit, match="injected"):
        merge.main()
    assert pending.exists()

    monkeypatch.setattr(merge, "run_chain", lambda: calls.append("success"))
    merge.main()
    assert calls == ["fail", "success"]
    assert not pending.exists()


def test_write_json_is_atomic_on_replace_failure(monkeypatch, tmp_path):
    path = tmp_path / "state.json"
    path.write_text('{"old": 1}', encoding="utf-8")

    def fail_replace(src, dst):
        raise OSError("injected replace failure")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="injected"):
        nq_state.write_json(path, {"new": 2})
    assert json.loads(path.read_text(encoding="utf-8")) == {"old": 1}
    assert not list(tmp_path.glob("*.tmp"))


def test_chain_rejects_incomplete_baseline(monkeypatch, tmp_path):
    monkeypatch.setattr(chain, "DATA", tmp_path)
    monkeypatch.setattr(bootstrap, "DATA", tmp_path)
    monkeypatch.setattr(bootstrap, "BASE", tmp_path / "lua_base")
    monkeypatch.setattr(
        bootstrap, "COMPLETE", tmp_path / "lua_base.complete", raising=False
    )

    def unexpected_run(*args, **kwargs):
        raise AssertionError("基线不完整时不应启动任何子流程")

    monkeypatch.setattr(chain.subprocess, "run", unexpected_run)
    with pytest.raises(SystemExit, match="基线不完整"):
        chain.run_chain()


class SyncFile:
    def __init__(self, path, barrier):
        self.path = path
        self.barrier = barrier

    def read_text(self, encoding):
        value = self.path.read_text(encoding=encoding)
        try:
            self.barrier.wait(timeout=0.2)
        except threading.BrokenBarrierError:
            pass
        return value

    def write_text(self, value, encoding):
        return self.path.write_text(value, encoding=encoding)

    def __getattr__(self, name):
        return getattr(self.path, name)

    def __fspath__(self):
        return str(self.path)


class FakeData:
    def __init__(self, root, tweets):
        self.root = root
        self.tweets = tweets

    def __truediv__(self, name):
        return self.tweets if name == "tweets.json" else self.root / name

    def mkdir(self, **kwargs):
        return self.root.mkdir(**kwargs)


def test_concurrent_ingress_does_not_lose_tweets(monkeypatch, tmp_path):
    data_root = tmp_path / "data"
    data_root.mkdir()
    tweets_path = data_root / "tweets.json"
    tweets_path.write_text("{}", encoding="utf-8")
    data = FakeData(data_root, SyncFile(tweets_path, threading.Barrier(2)))
    state = data_root / "sync_state.json"
    state.write_text(
        json.dumps({"source": "fxtwitter_v2", "last_original_id": "100"}),
        encoding="utf-8",
    )
    pending = data_root / "chain_pending.json"

    monkeypatch.setattr(auto, "DATA", data)
    monkeypatch.setattr(auto, "STATE", state)
    monkeypatch.setattr(auto, "PENDING", pending, raising=False)
    monkeypatch.setattr(auto.bootstrap, "needed", lambda: False)
    monkeypatch.setattr(auto, "script_args", lambda: False)
    monkeypatch.setattr(auto.pwb, "info", lambda *args: None)
    _stub_chain(monkeypatch, lambda: None)

    def fetch_quotes(session, *, stop_id=None, stop_before=None, **_kwargs):
        tid = "201" if threading.current_thread().name == "worker-a" else "202"
        return {tid: "日文"}, tid

    monkeypatch.setattr(auto, "fetch_quotes", fetch_quotes)
    errors = []

    def run_worker():
        try:
            auto.main()
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - 异常带回主线程断言
            errors.append(exc)

    workers = [
        threading.Thread(target=run_worker, name="worker-a"),
        threading.Thread(target=run_worker, name="worker-b"),
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=20)
    assert not errors and all(not worker.is_alive() for worker in workers)
    assert set(json.loads(tweets_path.read_text(encoding="utf-8"))) == {"201", "202"}


def _chain_baseline(monkeypatch, data, month="2026-01"):
    text = build.emit_table([{"fields": [("src", '"', f"{month}-01 基线")]}])
    for folder in ("lua_base", "lua_live"):
        (data / folder).mkdir(parents=True, exist_ok=True)
        (data / folder / f"{month}.lua").write_text(text, encoding="utf-8")
    monkeypatch.setattr(bootstrap, "DATA", data)
    monkeypatch.setattr(bootstrap, "BASE", data / "lua_base")
    monkeypatch.setattr(bootstrap, "COMPLETE", data / "lua_base.complete")
    bootstrap.write_complete()
    return text


def test_chain_dash_m_executes_under_real_lock(monkeypatch, tmp_path):
    import runpy

    from filelock import FileLock, Timeout

    data = tmp_path / "data"
    live = _chain_baseline(monkeypatch, data)
    lock_path = data / "state.lock"
    monkeypatch.setattr(pkg, "DATA", data)
    monkeypatch.setattr(chain, "DATA", data)

    stages = []
    held_checks = []

    def fake_run(cmd, **kwargs):
        assert cmd[0] == sys.executable and cmd[1] == "-m"
        stage = cmd[2].rsplit(".", 1)[-1]
        stages.append(stage)

        outcome = []

        def probe():
            try:
                with FileLock(str(lock_path), timeout=0.1, is_singleton=False):
                    outcome.append("acquired")
            except Timeout, RuntimeError:
                outcome.append("blocked")

        t = threading.Thread(target=probe)
        t.start()
        t.join(timeout=3)
        held_checks.append(outcome == ["blocked"])
        return CompletedProcess(cmd, 0, stdout="跳过翻译：无 key\n", stderr="")

    monkeypatch.setattr(chain.subprocess, "run", fake_run)
    monkeypatch.delitem(sys.modules, "src.nekoquote.chain", raising=False)
    monkeypatch.setattr(sys, "argv", ["chain"])
    runpy.run_module("src.nekoquote.chain", run_name="__main__")

    assert stages == ["translate", "build", "verify_rt", "deploy"]
    assert held_checks == [True, True, True, True]
    with FileLock(str(lock_path), timeout=1, is_singleton=False):
        pass
    assert (data / "lua_live/2026-01.lua").read_text(encoding="utf-8") == live


def test_chain_failure_preserves_lua_live_and_pending(monkeypatch, tmp_path):
    data = tmp_path / "data"
    live = _chain_baseline(monkeypatch, data)
    pending = data / "chain_pending.json"
    pending.touch()
    monkeypatch.setattr(chain, "DATA", data)

    stages = []

    def fake_run(cmd, **kwargs):
        stage = cmd[2].rsplit(".", 1)[-1]
        stages.append(stage)
        return CompletedProcess(
            cmd, 1 if stage == "build" else 0, stdout="", stderr="boom"
        )

    monkeypatch.setattr(chain.subprocess, "run", fake_run)
    with pytest.raises(SystemExit, match="nekoquote.build 失败"):
        chain.run_chain()
    assert stages == ["translate", "build"]
    assert (data / "lua_live" / "2026-01.lua").read_text(encoding="utf-8") == live
    assert pending.exists()


def test_chain_rejects_empty_lua_base_even_with_complete_marker(monkeypatch, tmp_path):
    data = tmp_path / "data"
    _chain_baseline(monkeypatch, data)
    monkeypatch.setattr(chain, "DATA", data)
    (data / "lua").mkdir()
    (data / "lua" / "2026-01.lua").write_text("RAW ONLY\n", encoding="utf-8")

    # 旧版空标记不校验文件清单。保留有效的 lua_live，只清空 lua_base。
    (data / "lua_base.complete").write_bytes(b"")
    assert not bootstrap.needed()
    (data / "lua_base" / "2026-01.lua").unlink()
    monkeypatch.setattr(
        chain.subprocess,
        "run",
        lambda *a, **k: pytest.fail("空 lua_base 不得进入构建部署"),
    )
    with pytest.raises(SystemExit, match="基线"):
        chain.run_chain()


def _setup_auto_env(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    state = data / "sync_state.json"
    pending = data / "chain_pending.json"
    tweets = data / "tweets.json"
    nq_state.write_json(state, {"source": auto.SOURCE, "last_original_id": "100"})
    nq_state.write_json(tweets, {})
    monkeypatch.setattr(auto, "DATA", data)
    monkeypatch.setattr(auto, "STATE", state)
    monkeypatch.setattr(auto, "PENDING", pending)
    monkeypatch.setattr(auto.bootstrap, "needed", lambda: False)
    monkeypatch.setattr(auto, "script_args", lambda: False)
    monkeypatch.setattr(auto.pwb, "info", lambda *args: None)
    monkeypatch.setattr(auto, "make_session", lambda: object())
    return data, state, pending, tweets


def test_auto_recovers_legacy_empty_pending_before_new_batch(monkeypatch, tmp_path):
    _data, state, pending, tweets = _setup_auto_env(monkeypatch, tmp_path)
    nq_state.write_json(
        tweets, {"200": {"text": "旧批次", "author": "nezumiironyanko"}}
    )
    pending.touch()  # 旧版 mark_pending 留下的空文件

    monkeypatch.setattr(
        auto,
        "fetch_quotes",
        lambda s, *, stop_id, stop_before, **_kwargs: ({"300": "新推"}, "300"),
    )
    seen = []
    outcome = {"fail": True}

    def fake_chain():
        keys = sorted(json.loads(tweets.read_text(encoding="utf-8")))
        seen.append(keys)
        if outcome["fail"]:
            raise SystemExit("旧批次恢复失败")

    _stub_chain(monkeypatch, fake_chain)
    with pytest.raises(SystemExit, match="旧批次恢复失败"):
        auto.main()
    # 恢复失败：不得先接纳新批，不得推进水位或清 pending
    assert seen == [["200"]]
    assert json.loads(tweets.read_text(encoding="utf-8")).get("300") is None
    assert json.loads(state.read_text(encoding="utf-8"))["last_original_id"] == "100"
    assert pending.exists()

    seen.clear()
    outcome["fail"] = False
    auto.main()
    assert seen == [["200"], ["200", "300"]]
    assert not pending.exists()
    assert json.loads(state.read_text(encoding="utf-8"))["last_original_id"] == "300"
    stored = json.loads(tweets.read_text(encoding="utf-8"))
    assert stored["200"]["text"] == "旧批次"
    assert stored["300"]["text"] == "新推"


def test_merge_recovers_old_pending_before_new_batch(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    nq_state.write_json(
        data / "tweets.json",
        {"200": {"text": "旧批次", "author": "nezumiironyanko"}},
    )
    pending = data / "chain_pending.json"
    pending.touch()
    export = tmp_path / "export"
    export.mkdir()
    tid = "123456789012345678"
    (export / "messages.json").write_text(
        json.dumps(
            [
                {
                    "content": f"新推正文\n[Link](https://x.com/nezumiironyanko/status/{tid})"
                }
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(merge, "DATA", data)
    monkeypatch.setattr(merge, "PENDING", pending)
    monkeypatch.setattr(sys, "argv", ["merge", str(export)])

    seen = []
    outcome = {"fail": True}

    def fake_chain():
        seen.append(
            sorted(json.loads((data / "tweets.json").read_text(encoding="utf-8")))
        )
        if outcome["fail"]:
            raise SystemExit("merge 恢复失败")

    monkeypatch.setattr(merge, "run_chain", fake_chain)
    with pytest.raises(SystemExit, match="merge 恢复失败"):
        merge.main()
    assert seen == [["200"]]
    assert tid not in json.loads((data / "tweets.json").read_text(encoding="utf-8"))
    assert pending.exists()

    seen.clear()
    outcome["fail"] = False
    merge.main()
    assert seen == [["200"], [tid, "200"]]
    assert not pending.exists()


@pytest.mark.parametrize("kind", ["missing", "file", "no_json", "bad_json", "bad_root"])
def test_merge_invalid_export_path_or_format_fails_without_side_effects(
    monkeypatch, tmp_path, kind
):
    data = tmp_path / "data"
    data.mkdir()
    tweets = data / "tweets.json"
    tweets.write_text('{"1": {"text": "保留"}}', encoding="utf-8")
    pending = data / "chain_pending.json"

    target = tmp_path / "export"
    if kind == "missing":
        pass
    elif kind == "file":
        target.write_text("not dir", encoding="utf-8")
    elif kind == "no_json":
        target.mkdir()
        (target / "readme.txt").write_text("x", encoding="utf-8")
    elif kind == "bad_json":
        target.mkdir()
        (target / "a.json").write_text("{broken", encoding="utf-8")
    elif kind == "bad_root":
        target.mkdir()
        (target / "a.json").write_text('{"unexpected": []}', encoding="utf-8")

    monkeypatch.setattr(merge, "DATA", data)
    monkeypatch.setattr(merge, "PENDING", pending)
    monkeypatch.setattr(sys, "argv", ["merge", str(target)])
    monkeypatch.setattr(merge, "run_chain", lambda: pytest.fail("无效导出不得触发全链"))
    with pytest.raises((OSError, ValueError, TypeError)):
        merge.main()
    assert tweets.read_text(encoding="utf-8") == '{"1": {"text": "保留"}}'
    assert not pending.exists()


def test_merge_supports_list_and_messages_wrapped_export_files(monkeypatch, tmp_path):
    target = tmp_path / "export"
    target.mkdir()
    (target / "1.json").write_text('[{"content": "a"}]', encoding="utf-8")
    (target / "2.json").write_text('{"messages": [{"content": "b"}]}', encoding="utf-8")
    msgs = merge._read_export_messages(target)
    assert [m["content"] for m in msgs] == ["a", "b"]


def test_auto_empty_text_original_and_null_cursor_do_not_advance_watermark(
    monkeypatch, tmp_path
):
    class _Resp:
        def __init__(self, status_code, payload=None):
            self.status_code = status_code
            self.payload = payload

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self):
            return self.payload

    class _Sess:
        def __init__(self, responses):
            self.responses = list(responses)

        def get(self, url, *, params, timeout):
            return self.responses.pop(0)

    def _status(tid, text):
        return {
            "type": "status",
            "id": str(tid),
            "text": text,
            "created_timestamp": int(tid),
            "author": {"screen_name": "nezumiironyanko"},
            "reposted_by": None,
        }

    def _page(results):
        return _Resp(200, {"code": 200, "results": results, "cursor": {"bottom": None}})

    _data, state, pending, tweets = _setup_auto_env(monkeypatch, tmp_path)
    chain_calls = []
    _stub_chain(monkeypatch, lambda: chain_calls.append("chain"))
    monkeypatch.setattr(
        auto,
        "fetch_quotes",
        lambda s, *, stop_id, stop_before, **_kwargs: fxtwitter.fetch_quotes(
            s, stop_id=stop_id, stop_before=stop_before, **_kwargs
        ),
    )

    # 新原创 300 为空正文；水位不应越过它推进到 300，也不应误入库空正文。
    session = _Sess([_page([_status(300, ""), _status(100, "边界")])])
    monkeypatch.setattr(auto, "make_session", lambda: session)
    auto.main()
    assert json.loads(state.read_text(encoding="utf-8"))["last_original_id"] == "100"
    assert json.loads(tweets.read_text(encoding="utf-8")) == {}
    assert chain_calls == []
    assert not pending.exists()

    # 游标为 null 且未抵达旧水位：fetch 抛错，状态与 tweets 原样保留。
    null_session = _Sess(
        [_Resp(200, {"code": 200, "results": [_status(500, "新")], "cursor": None})]
    )
    monkeypatch.setattr(auto, "make_session", lambda: null_session)
    with pytest.raises(RuntimeError, match="未抵达"):
        auto.main()
    assert json.loads(state.read_text(encoding="utf-8"))["last_original_id"] == "100"
    assert json.loads(tweets.read_text(encoding="utf-8")) == {}
    assert not pending.exists()


def test_end_to_end_doc_failure_then_same_month_new_push_via_merge(
    monkeypatch, tmp_path
):
    """月表已上 wiki 但 /doc 失败 -> pending 保留；同月新推到来时先恢复 /doc 再发新批。"""
    m1 = "Module:NekoQuote/2026-10"
    doc1 = m1 + "/doc"
    tid1 = "2105311705297846272"
    tid2 = "2105311705297846273"

    data = tmp_path / "data"
    for sub in ("lua_base", "lua", "lua_live"):
        (data / sub).mkdir(parents=True)
    base_lua = _chain_baseline(monkeypatch, data, "2026-10")
    (data / "main.lua").write_text("MAIN\n", encoding="utf-8")
    nq_state.write_json(data / "tweets.json", {})

    wiki = {
        "Module:NekoQuote": "MAIN",
        m1: base_lua.rstrip("\n"),
        # /doc 尚不存在
    }
    revisions = {k: 1 for k in wiki}
    saved = []
    fail_doc = {"on": True}

    class P:
        def __init__(self, title):
            self.title = title
            self.text = wiki.get(title, "")

        @property
        def latest_revision(self):
            return SimpleNamespace(revid=revisions.get(self.title))

        def exists(self):
            return self.title in wiki

        def save(self, **kwargs):
            if self.title == doc1 and fail_doc["on"]:
                fail_doc["on"] = False
                raise RuntimeError("injected doc outage")
            if kwargs.get("createonly") and self.title in wiki:
                raise EditConflictError(1)
            if not kwargs.get("createonly") and kwargs.get(
                "baserevid"
            ) != revisions.get(self.title):
                raise EditConflictError(1)
            wiki[self.title] = self.text.rstrip("\n")
            revisions[self.title] = revisions.get(self.title, 0) + 1
            saved.append(self.title)

    monkeypatch.setattr(pkg, "DATA", data)
    monkeypatch.setattr(chain, "DATA", data)
    monkeypatch.setattr(deploy, "DATA", data)
    monkeypatch.setattr(
        bootstrap, "COMPLETE", data / "lua_base.complete", raising=False
    )
    monkeypatch.setattr(
        pwb,
        "Site",
        lambda *a: SimpleNamespace(login=lambda: None, user=lambda: "IchiSanNi"),
    )
    monkeypatch.setattr(pwb, "Page", lambda site, title: P(title))

    # 只替换付费、网络和进程边界，真实构建、验证和部署必须能连续重放。
    monkeypatch.setattr(verify_rt, "DATA", data)

    def fake_subprocess(cmd, **kwargs):
        stage = cmd[2].rsplit(".", 1)[-1]
        if stage == "build":
            build.main(data)
        if stage == "verify_rt":
            return CompletedProcess(cmd, verify_rt.main(), stdout="", stderr="")
        if stage == "deploy":
            try:
                code = deploy.main()
            except Exception as exc:  # noqa: BLE001 - 模拟子进程异常转为非零退出码
                return CompletedProcess(cmd, 1, stdout="", stderr=str(exc))
            return CompletedProcess(cmd, code, stdout="", stderr="")
        return CompletedProcess(cmd, 0, stdout="no key skip", stderr="")

    monkeypatch.setattr(chain.subprocess, "run", fake_subprocess)

    export1 = tmp_path / "exp1"
    export1.mkdir()
    url1 = f"https://x.com/nezumiironyanko/status/{tid1}"
    (export1 / "m.json").write_text(
        json.dumps([{"content": f"第一条\n[Link]({url1})"}]), encoding="utf-8"
    )
    pending = data / "chain_pending.json"
    monkeypatch.setattr(merge, "DATA", data)
    monkeypatch.setattr(merge, "PENDING", pending)
    monkeypatch.setattr(sys, "argv", ["merge", str(export1)])

    with pytest.raises(SystemExit, match="nekoquote.deploy 失败"):
        merge.main()
    assert "第一条" in wiki[m1]
    assert doc1 not in wiki
    assert pending.exists()

    # 同月新推到来，走同一导出入口（包含新旧两条推）
    export2 = tmp_path / "exp2"
    export2.mkdir()
    url2 = f"https://x.com/nezumiironyanko/status/{tid2}"
    (export2 / "m.json").write_text(
        json.dumps(
            [
                {"content": f"第一条\n[Link]({url1})"},
                {"content": f"第二条\n[Link]({url2})"},
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", ["merge", str(export2)])
    merge.main()

    assert doc1 in wiki and wiki[doc1] == "{{NekoQuoteDoc}}"
    assert "第一条" in wiki[m1] and "第二条" in wiki[m1]
    assert not pending.exists()
    # /doc 恢复那轮重放不应重复保存已在线上的月表；只有新批次才真正更新月表
    assert saved.count(m1) == 2
    assert (data / "lua_live" / "2026-10.lua").read_text(encoding="utf-8") == (
        data / "lua" / "2026-10.lua"
    ).read_text(encoding="utf-8")


def test_auto_legacy_null_last_original_id_migrates_without_crash(
    monkeypatch, tmp_path
):
    _data, state, _pending, _tweets = _setup_auto_env(monkeypatch, tmp_path)
    nq_state.write_json(state, {"source": auto.SOURCE, "last_original_id": None})
    seen = []

    def fake_fetch(session, *, stop_id, stop_before, **_kwargs):
        seen.append((stop_id, stop_before))
        return {}, None

    monkeypatch.setattr(auto, "fetch_quotes", fake_fetch)
    _stub_chain(monkeypatch, lambda: None)
    auto.main()
    assert seen == [(None, auto.MIGRATION_SINCE)]


def test_auto_recovers_partial_months_before_storing_new_push(monkeypatch, tmp_path):
    """多页部分成功后同月来新推：自动入口先跑完旧批全链，再入库新批并推进水位。"""
    data = tmp_path / "data"
    data.mkdir()
    nq_state.write_json(
        data / "tweets.json",
        {
            "200": {"text": "旧一月", "author": "nezumiironyanko"},
            "201": {"text": "旧二月", "author": "nezumiironyanko"},
        },
    )
    nq_state.write_json(
        data / "sync_state.json", {"source": auto.SOURCE, "last_original_id": "100"}
    )
    pending = data / "chain_pending.json"
    pending.touch()
    # 线上多页部分部署结果由 fake_chain 记录并模拟更新。
    online = {"m1": "BASE", "m2": "BASE"}
    steps = []

    monkeypatch.setattr(auto, "DATA", data)
    monkeypatch.setattr(auto, "STATE", data / "sync_state.json")
    monkeypatch.setattr(auto, "PENDING", pending)
    monkeypatch.setattr(auto.bootstrap, "needed", lambda: False)
    monkeypatch.setattr(auto, "script_args", lambda: False)
    monkeypatch.setattr(auto.pwb, "info", lambda *args: None)
    monkeypatch.setattr(auto, "make_session", lambda: object())
    monkeypatch.setattr(
        auto,
        "fetch_quotes",
        lambda s, *, stop_id, stop_before, **_kwargs: ({"202": "同月新推"}, "202"),
    )

    def fake_chain():
        tw = json.loads((data / "tweets.json").read_text(encoding="utf-8"))
        keys = sorted(tw)
        steps.append((keys, dict(online)))
        if "202" not in tw:
            # 旧批次恢复：m2 补上，m1 与线上一致
            online["m2"] = "BASE+旧二月"
        else:
            online["m1"] = "BASE+旧一月+同月新推"

    _stub_chain(monkeypatch, fake_chain)
    auto.main()
    assert steps[0][0] == ["200", "201"]  # 恢复旧批时不含新推 202
    assert steps[1][0] == ["200", "201", "202"]
    assert online == {"m1": "BASE+旧一月+同月新推", "m2": "BASE+旧二月"}
    assert (
        json.loads((data / "sync_state.json").read_text(encoding="utf-8"))[
            "last_original_id"
        ]
        == "202"
    )
    assert not pending.exists()


def test_pending_marker_helpers_and_ingress_ids(monkeypatch, tmp_path):
    pending = tmp_path / "chain_pending.json"
    assert nq_state.pending_ids(pending) == set()
    pending.touch()
    assert nq_state.pending_ids(pending) == set()
    nq_state.write_json(pending, {})
    assert nq_state.pending_ids(pending) == set()
    nq_state.mark_pending(pending, {"ids": ["300", "100", "300", 7, "abc"]})
    assert nq_state.pending_ids(pending) == {"100", "300"}

    # 自动入口先写携带新 ID 的标记，再落 tweets.json。
    data = tmp_path / "auto_data"
    data.mkdir()
    (data / "tweets.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(auto, "DATA", data)
    monkeypatch.setattr(auto, "PENDING", data / "chain_pending.json")
    assert auto._store_new_quotes({"300": "日文", "100": "旧字"}) is True
    marker = json.loads((data / "chain_pending.json").read_text(encoding="utf-8"))
    assert marker["ids"] == ["100", "300"]

    # 手工合流入库同样先写携带新 ID 的标记。
    mdata = tmp_path / "merge_data"
    mdata.mkdir()
    mtw = mdata / "tweets.json"
    mtw.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(merge, "DATA", mdata)
    monkeypatch.setattr(merge, "PENDING", mdata / "chain_pending.json")
    merge._store_new_tweets(mtw, {}, {"2105311705297846272": "手合"})
    mmarker = json.loads((mdata / "chain_pending.json").read_text(encoding="utf-8"))
    assert mmarker["ids"] == ["2105311705297846272"]


def _tl_item(tid, text="正文"):
    return {
        "type": "status",
        "id": str(tid),
        "text": text,
        "created_timestamp": int(tid),
        "author": {"screen_name": "nezumiironyanko"},
        "reposted_by": None,
    }


class _TimelineSession:
    def __init__(self):
        self.routes = {}
        self.calls = []

    def set_pages(self, *pages):
        self.routes = {}
        cursor = None
        for i, items in enumerate(pages):
            nxt = f"c{i}" if i + 1 < len(pages) else None
            self.routes[cursor] = {
                "code": 200,
                "results": list(items),
                "cursor": {"bottom": nxt},
            }
            cursor = nxt

    def get(self, url, *, params, timeout):
        self.calls.append(params.copy())
        payload = self.routes.get(
            params.get("cursor"),
            {"code": 200, "results": [], "cursor": {"bottom": None}},
        )
        return SimpleNamespace(
            status_code=200,
            raise_for_status=lambda: None,
            json=lambda: payload,
        )


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_auto_middle_empty_gap_tracked_and_recovered_without_extra_chain(
    monkeypatch, tmp_path
):
    _data, state, pending, tweets = _setup_auto_env(monkeypatch, tmp_path)
    session = _TimelineSession()
    monkeypatch.setattr(auto, "make_session", lambda: session)
    chains = []
    _stub_chain(monkeypatch, lambda: chains.append("chain"))

    # 水位 100；300 有文、200 暂时空文：300 入库并推进水位，200 记入待核空文。
    session.set_pages([_tl_item(300, "新"), _tl_item(200, ""), _tl_item(100, "边界")])
    auto.main()
    assert set(_read_json(tweets)) == {"300"}
    assert _read_json(state)["last_original_id"] == "300"
    assert _read_json(state)["empty_ids"] == ["200"]
    assert chains == ["chain"]
    assert not pending.exists()
    assert len(session.calls) == 1

    # 次轮 200 仍空：不重复跑全链（无新增零翻译），已见过的空文不额外翻页。
    session.calls.clear()
    auto.main()
    assert set(_read_json(tweets)) == {"300"}
    assert _read_json(state)["last_original_id"] == "300"
    assert _read_json(state)["empty_ids"] == ["200"]
    assert chains == ["chain"]
    assert not pending.exists()
    assert len(session.calls) == 1

    # 200 补到正文且同时来新推 400：两者一起正常入库部署并清除空文标记。
    session.calls.clear()
    session.set_pages(
        [
            _tl_item(400, "更新"),
            _tl_item(300, "新"),
            _tl_item(200, "补文"),
            _tl_item(100, "边界"),
        ]
    )
    auto.main()
    stored = _read_json(tweets)
    assert set(stored) == {"200", "300", "400"}
    assert stored["200"]["text"] == "补文"
    assert stored["400"]["text"] == "更新"
    assert stored["200"]["src"] == auto.SOURCE
    assert _read_json(state) == {
        "source": auto.SOURCE,
        "last_original_id": "400",
    }
    assert chains == ["chain", "chain"]
    assert not pending.exists()
    assert len(session.calls) == 1


def test_auto_permanent_media_gap_never_blocks_new_or_scans_forever(
    monkeypatch, tmp_path
):
    _data, state, pending, tweets = _setup_auto_env(monkeypatch, tmp_path)
    session = _TimelineSession()
    monkeypatch.setattr(auto, "make_session", lambda: session)
    chains = []
    _stub_chain(monkeypatch, lambda: chains.append("chain"))

    session.set_pages([_tl_item(300, "新"), _tl_item(200, ""), _tl_item(100, "边界")])
    auto.main()
    assert _read_json(state)["empty_ids"] == ["200"]

    # 永久媒体空文 200 仍在：后续正常新推照常入库推进，不被 200 卡住。
    session.set_pages(
        [
            _tl_item(401, "四"),
            _tl_item(300, "新"),
            _tl_item(200, ""),
            _tl_item(100, "边界"),
        ]
    )
    auto.main()
    assert set(_read_json(tweets)) == {"300", "401"}
    assert _read_json(state)["last_original_id"] == "401"
    assert _read_json(state)["empty_ids"] == ["200"]
    assert len(chains) == 2

    # 200 被作者删除而从时间线消失：复查有界且不报错，水位和正常链不受影响。
    session.calls.clear()
    session.set_pages(
        [
            _tl_item(402, "五"),
            _tl_item(401, "四"),
            _tl_item(300, "新"),
            _tl_item(100, "边界"),
        ],
        [_tl_item(250, "旧"), _tl_item(90, "更早")],
    )
    auto.main()
    assert set(_read_json(tweets)) == {"300", "401", "402"}
    assert _read_json(state)["last_original_id"] == "402"
    assert not pending.exists()
    assert len(chains) == 3
    assert len(session.calls) == 2

    # 无新推时 200 仍未再现：不再触发全链，也不刷翻译。
    session.set_pages([_tl_item(402, "五"), _tl_item(401, "四"), _tl_item(300, "新")])
    auto.main()
    assert len(chains) == 3
    assert set(_read_json(tweets)) == {"300", "401", "402"}
    assert not pending.exists()


def test_auto_middle_gap_chain_failure_preserves_watermark_and_recovers(
    monkeypatch, tmp_path
):
    _data, state, pending, tweets = _setup_auto_env(monkeypatch, tmp_path)
    initial_state = _read_json(state)
    session = _TimelineSession()
    monkeypatch.setattr(auto, "make_session", lambda: session)
    session.set_pages([_tl_item(300, "新"), _tl_item(200, ""), _tl_item(100, "边界")])
    outcome = {"fail": True}
    chains = []

    def fake_chain():
        keys = sorted(_read_json(tweets))
        chains.append(keys)
        if outcome["fail"]:
            raise SystemExit("injected chain failure")

    _stub_chain(monkeypatch, fake_chain)
    with pytest.raises(SystemExit, match="injected chain failure"):
        auto.main()

    # 全链失败：水位与状态文件原样保留，pending 保留，不越过未确认项。
    assert _read_json(state) == initial_state
    assert pending.exists()
    assert set(_read_json(tweets)) == {"300"}

    outcome["fail"] = False
    session.set_pages(
        [_tl_item(300, "新"), _tl_item(200, "补文"), _tl_item(100, "边界")]
    )
    auto.main()
    assert set(_read_json(tweets)) == {"200", "300"}
    assert _read_json(state) == {
        "source": auto.SOURCE,
        "last_original_id": "300",
    }
    assert not pending.exists()


def test_auto_check_ids_across_pages_keeps_exact_boundary(monkeypatch, tmp_path):
    _data, state, _pending, tweets = _setup_auto_env(monkeypatch, tmp_path)
    nq_state.write_json(
        state,
        {"source": auto.SOURCE, "last_original_id": "300", "empty_ids": ["200"]},
    )
    nq_state.write_json(tweets, {"300": {"text": "新", "author": "nezumiironyanko"}})
    session = _TimelineSession()
    monkeypatch.setattr(auto, "make_session", lambda: session)
    chains = []
    _stub_chain(monkeypatch, lambda: chains.append("chain"))

    # 页内乱序 + 跨页才遇到旧空文 200 与水位 300；边界页处理完即停，不抓第 3 页。
    session.set_pages(
        [_tl_item(350, "乱序"), _tl_item(400, "新400"), _tl_item(380, "乱序")],
        [
            _tl_item(200, "补200"),
            _tl_item(150, "界下旧推"),
            _tl_item(300, "水位"),
            _tl_item(250, "界下旧推"),
        ],
        [_tl_item(50, "不应抓取")],
    )
    auto.main()
    assert set(_read_json(tweets)) == {"200", "300", "350", "380", "400"}
    assert _read_json(tweets)["200"]["text"] == "补200"
    assert _read_json(state) == {
        "source": auto.SOURCE,
        "last_original_id": "400",
    }
    assert chains == ["chain"]
    assert len(session.calls) == 2
    assert session.calls[1]["cursor"] == "c0"


@pytest.mark.parametrize("raw_gaps", [None, "200", {}, [123, "abc"]])
def test_auto_malformed_empty_ids_state_compatible(monkeypatch, tmp_path, raw_gaps):
    _data, state, _pending, _tweets = _setup_auto_env(monkeypatch, tmp_path)
    nq_state.write_json(
        state,
        {
            "source": auto.SOURCE,
            "last_original_id": "100",
            "empty_ids": raw_gaps,
        },
    )
    session = _TimelineSession()
    monkeypatch.setattr(auto, "make_session", lambda: session)
    session.set_pages([_tl_item(300, "新"), _tl_item(100, "边界")])
    chains = []
    _stub_chain(monkeypatch, lambda: chains.append("chain"))

    auto.main()

    assert chains == ["chain"]
    assert _read_json(state) == {
        "source": auto.SOURCE,
        "last_original_id": "300",
    }


@pytest.mark.parametrize("empty_first", [True, False])
def test_complete_duplicate_closes_gap(monkeypatch, tmp_path, empty_first):
    _, state, _, tweets = _setup_auto_env(monkeypatch, tmp_path)
    session = _TimelineSession()
    monkeypatch.setattr(auto, "make_session", lambda: session)
    _stub_chain(monkeypatch, lambda: None)
    duplicate = [_tl_item(200, ""), _tl_item(200, "实际正文")]
    if not empty_first:
        duplicate.reverse()
    session.set_pages([_tl_item(300, "新"), *duplicate, _tl_item(100, "边界")])
    auto.main()
    assert _read_json(tweets)["200"]["text"] == "实际正文"
    assert "empty_ids" not in _read_json(state)


def _snowflake_at(year, month, day, hour=12):
    dt = datetime(year, month, day, hour, tzinfo=build.JST)
    return str((int(dt.timestamp() * 1000) - build.EPOCH) << 22)


def _auto_real_chain_env(monkeypatch, tmp_path, session, watermark):
    from test_nekoquote_pull_wiki import make_world

    data, h, w = make_world(monkeypatch, tmp_path, {}, {})
    monkeypatch.setattr(auto, "STATE", data / "sync_state.json")
    monkeypatch.setattr(auto, "PENDING", data / "chain_pending.json")
    monkeypatch.setattr(auto, "script_args", lambda: None)
    monkeypatch.setattr(auto.config, "simulate", False)
    for mod in (auto, chain, translate):
        monkeypatch.setattr(mod, "DATA", data)
    monkeypatch.setattr(
        translate,
        "get_config",
        lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("offline")),
    )
    nq_state.write_json(
        auto.STATE, {"source": auto.SOURCE, "last_original_id": watermark}
    )
    monkeypatch.setattr(auto, "make_session", lambda: session)

    def stage(cmd, **kwargs):
        name = cmd[2].rsplit(".", 1)[-1]
        code = {
            "translate": translate._run_translation,
            "build": lambda: build.main(data),
            "verify_rt": lambda: verify_rt.main(data),
            "deploy": deploy.main,
        }[name]() or 0
        return CompletedProcess(cmd, code, stdout="", stderr="")

    monkeypatch.setattr(chain, "subprocess", SimpleNamespace(run=stage), raising=True)
    return data, h, w


def test_auto_out_of_range_future_id_never_sets_watermark_or_blocks_smaller(
    monkeypatch, tmp_path
):
    base_id = _snowflake_at(2026, 10, 1)
    valid2 = _snowflake_at(2026, 10, 5)
    valid3 = _snowflake_at(2026, 10, 10)
    future = _snowflake_at(datetime.now(build.JST).year + 1, 6, 1)
    session = _TimelineSession()
    session.set_pages([_tl_item(future, "时间越界"), _tl_item(base_id, "边界")])
    data, _, w = _auto_real_chain_env(monkeypatch, tmp_path, session, base_id)
    initial_state = _read_json(data / "sync_state.json")

    with pytest.raises(SystemExit):
        auto.main()
    assert _read_json(auto.STATE)["last_original_id"] == base_id
    assert future not in _read_json(data / "tweets.json")
    assert "时间越界" not in w.get("Module:NekoQuote/2026-10", "")
    assert not auto.PENDING.exists()

    # 后续更小的合法 ID 不应被未来水位边界过滤。
    session.set_pages([_tl_item(valid2, "正常乙"), _tl_item(base_id, "边界")])
    auto.main()
    assert _read_json(auto.STATE)["last_original_id"] == valid2
    assert "正常乙" in w["Module:NekoQuote/2026-10"]
    assert not auto.PENDING.exists()
    assert valid3 not in _read_json(data / "tweets.json")
    assert _read_json(data / "sync_state.json")["last_original_id"] != future
    assert initial_state["last_original_id"] == base_id


def test_auto_future_plus_valid_deploys_valid_and_keeps_future_unresolved(
    monkeypatch, tmp_path
):
    base_id = _snowflake_at(2026, 10, 1)
    valid2 = _snowflake_at(2026, 10, 5)
    valid3 = _snowflake_at(2026, 10, 10)
    future = _snowflake_at(datetime.now(build.JST).year + 1, 6, 1)
    session = _TimelineSession()
    f_item = _tl_item(future, "时间越界")
    f_item["id"] = int(future)  # int 形态 ID 同样拦截
    session.set_pages([f_item, _tl_item(valid2, "正常乙"), _tl_item(base_id, "边界")])
    data, _, w = _auto_real_chain_env(monkeypatch, tmp_path, session, base_id)

    with maintenance.capture() as batch, pytest.raises(SystemExit):
        auto.main()
    state = _read_json(auto.STATE)
    assert state["last_original_id"] == valid2
    assert future in state.get("unresolved_ids", [])
    assert batch.completed and future in str(batch.events)
    assert valid2 not in str(batch.events) and "时间越界" not in str(batch.events)
    assert "正常乙" in w["Module:NekoQuote/2026-10"]
    assert "时间越界" not in w["Module:NekoQuote/2026-10"]
    assert future not in _read_json(data / "tweets.json")
    assert not auto.PENDING.exists()

    # 下一轮更小正常推仍收得到；未决项继续列出且不定义水位。
    session.set_pages(
        [
            f_item,
            _tl_item(valid3, "正常丙"),
            _tl_item(valid2, "乙重复"),
            _tl_item(base_id, "边界"),
        ]
    )
    with pytest.raises(SystemExit):
        auto.main()
    state = _read_json(auto.STATE)
    assert state["last_original_id"] == valid3
    assert future in state.get("unresolved_ids", [])
    assert "正常丙" in w["Module:NekoQuote/2026-10"]


def test_bootstrap_seed_skips_future_id_and_rejects_all_invalid(monkeypatch, tmp_path):
    base_id = _snowflake_at(2026, 10, 1)
    future = _snowflake_at(datetime.now(build.JST).year + 1, 6, 1)
    data = tmp_path / "data"
    data.mkdir()
    (data / "tweets.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(auto, "DATA", data)
    monkeypatch.setattr(auto, "STATE", data / "sync_state.json")
    monkeypatch.setattr(auto, "PENDING", data / "chain_pending.json")
    monkeypatch.setattr(auto.bootstrap, "needed", lambda: False)
    monkeypatch.setattr(auto.pwb, "info", lambda *a: None)
    monkeypatch.setattr(auto, "script_args", lambda: False)
    _stub_chain(monkeypatch, lambda: None)

    session = _TimelineSession()
    session.set_pages([_tl_item(future, "未来"), _tl_item(base_id, "合法")])
    monkeypatch.setattr(auto, "make_session", lambda: session)
    with pytest.raises(SystemExit):
        auto.main()
    state = _read_json(auto.STATE)
    assert state["last_original_id"] == base_id
    assert future in state.get("unresolved_ids", [])
    assert _read_json(data / "tweets.json") == {}

    # 全新状态且时间线只有越界 ID：播种失败，不写 sync_state.json。
    (data / "sync_state.json").unlink()
    session.set_pages([_tl_item(future, "未来")])
    with pytest.raises(RuntimeError, match="未找到长月原创"):
        auto.main()
    assert not (data / "sync_state.json").exists()


def test_auto_reconciles_batch_ids_against_built_output_not_exit_code(
    monkeypatch, tmp_path
):
    _data, state, pending, _tweets = _setup_auto_env(monkeypatch, tmp_path)
    monkeypatch.setattr(
        auto,
        "fetch_quotes",
        lambda s, *, stop_id, stop_before, **_kw: (
            {"201": "甲", "202": "乙"},
            "202",
        ),
    )

    def partial_build():
        out = state.parent / "lua_live"
        out.mkdir(exist_ok=True)
        fields = [("src", '"', "https://twitter.com/nezumiironyanko/status/201")]
        (out / "2010-11.lua").write_text(
            build.emit_table([{"fields": fields}]), encoding="utf-8"
        )

    monkeypatch.setattr(auto, "run_chain", partial_build)
    with pytest.raises(SystemExit):
        auto.main()
    assert pending.exists()
    assert _read_json(state)["last_original_id"] == "100"

    # 正对照：本批 201、202 都进入已确认快照后才推进水位并清 pending。
    def full_build():
        out = state.parent / "lua_live"
        fields1 = [("src", '"', "https://twitter.com/nezumiironyanko/status/201")]
        fields2 = [("src", '"', "https://twitter.com/nezumiironyanko/status/202")]
        (out / "2010-11.lua").write_text(
            build.emit_table([{"fields": fields1}, {"fields": fields2}]),
            encoding="utf-8",
        )

    monkeypatch.setattr(auto, "run_chain", full_build)
    auto.main()
    assert not pending.exists()
    assert _read_json(state)["last_original_id"] == "202"


def test_auto_pending_ids_missing_from_tweets_not_treated_as_success(
    monkeypatch, tmp_path
):
    _data, state, pending, _tweets = _setup_auto_env(monkeypatch, tmp_path)
    nq_state.mark_pending(pending, {"ids": ["200"]})
    before_state = _read_json(state)
    monkeypatch.setattr(
        auto,
        "fetch_quotes",
        lambda *a, **k: ({}, None),
    )
    chains = []
    monkeypatch.setattr(auto, "run_chain", lambda: chains.append("chain"))

    with pytest.raises(SystemExit):
        auto.main()
    assert chains == []
    assert pending.exists()
    assert _read_json(state) == before_state


@pytest.mark.parametrize("state_kind", ["missing", "local", "quoted", "duplicate"])
def test_auto_requires_confirmed_status_source_before_advancing(
    monkeypatch, tmp_path, state_kind
):
    data, state, pending, tweets = _setup_auto_env(monkeypatch, tmp_path)
    monkeypatch.setattr(auto, "fetch_quotes", lambda *a, **kw: ({"201": "原文"}, "201"))
    if state_kind == "duplicate":
        nq_state.write_json(
            tweets, {"201": {"text": "原文", "author": fxtwitter.AUTHOR}}
        )

    def incomplete():
        if state_kind in {"missing", "duplicate"}:
            return
        reference = "https://twitter.com/nezumiironyanko/status/201"
        row = {"fields": [("src", '"', reference)]}
        if state_kind == "quoted":
            row = {"fields": [("src", '"', "别条"), ("jt", '"', reference)]}
        for name in ("lua", "lua_live"):
            if name == "lua_live" and state_kind == "local":
                continue
            (data / name).mkdir(exist_ok=True)
            (data / name / "2010-11.lua").write_text(
                build.emit_table([row]), encoding="utf-8"
            )

    monkeypatch.setattr(auto, "run_chain", incomplete)
    with pytest.raises(SystemExit, match="未确认"):
        auto.main()
    assert _read_json(state)["last_original_id"] == "100"
    if state_kind != "duplicate":
        assert nq_state.pending_ids(pending) == {"201"}


def test_manual_invalid_id_never_creates_an_unpublishable_pending(tmp_path):
    tw = tmp_path / "tweets.json"
    nq_state.write_json(tw, {})
    with pytest.raises(ValueError, match="越界"):
        merge._store_new_tweets(tw, {}, {"99999999999999999999": "异常 ID"})
    assert not (tmp_path / "chain_pending.json").exists()
    assert _read_json(tw) == {}


def test_chain_non_full_stages_keep_order_with_move_journal(monkeypatch, tmp_path):
    data = tmp_path / "data"
    _chain_baseline(monkeypatch, data)
    (data / "month_moves.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(chain, "DATA", data)
    stages = []

    def fake_run(cmd, **kwargs):
        stages.append(cmd[2].rsplit(".", 1)[-1])
        return CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(chain.subprocess, "run", fake_run)
    chain.run_chain(stages=("build", "verify_rt"))
    assert stages == ["build", "verify_rt"]


def test_chain_move_journal_deploy_failure_never_starts_translate(
    monkeypatch, tmp_path
):
    data = tmp_path / "data"
    _chain_baseline(monkeypatch, data)
    (data / "month_moves.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(chain, "DATA", data)
    stages = []

    def fake_run(cmd, **kwargs):
        stage = cmd[2].rsplit(".", 1)[-1]
        stages.append(stage)
        return CompletedProcess(cmd, 1, stdout="", stderr="journal mismatch")

    monkeypatch.setattr(chain.subprocess, "run", fake_run)
    with pytest.raises(SystemExit, match="nekoquote.deploy 失败"):
        chain.run_chain()
    assert stages == ["deploy"]


def test_state_lock_recovers_interrupted_only_outermost_not_nested_or_inherited(
    monkeypatch, tmp_path
):
    data = tmp_path / "data"
    calls = []
    monkeypatch.setattr(resume, "recover_interrupted", lambda d: calls.append(Path(d)))

    with nq_state.state_lock(data):
        assert calls == [data]
        with nq_state.state_lock(data):
            pass
        with nq_state.stage_lock(data):
            pass
        monkeypatch.setenv("NEKOQUOTE_LOCKED_DATA", str(data.resolve()))
        with nq_state.stage_lock(data):
            pass
        assert calls == [data]
    assert calls == [data]

    monkeypatch.delenv("NEKOQUOTE_LOCKED_DATA", raising=False)
    with nq_state.stage_lock(data):
        assert calls == [data, data]
