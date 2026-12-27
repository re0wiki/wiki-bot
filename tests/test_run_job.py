"""任务命令行、循环调度与写锁的离线测试。"""

import runpy
import sys
import time
from subprocess import CalledProcessError

import pytest
from repo_loader import REPO_ROOT, load_module

from src.jobs.jobs import jobs

rj = load_module("run_job", "src/jobs/run_job.py")


def test_cmd_uses_current_interpreter():
    """必须用 sys.executable：裸 "python" 从 PATH 解析，可能跑错版本。"""
    cmd = rj.build_cmd(["touch"])
    assert cmd[0] == sys.executable
    assert cmd[1] == "pwb/pwb.py"
    assert cmd[2] == "touch"


def test_normal_job_gets_always():
    assert rj.build_cmd(["replace", "-fix:misc"])[-1] == "-always"


def test_isbn_scans_main_namespace_instead_of_insource():
    command = next(job.cmd for job in jobs if job.name == "fix:isbn")
    assert "-start:!" in command
    assert not any("insource:" in arg for arg in command)


def test_simulate_replaces_always():
    cmd = rj.build_cmd(["replace", "-fix:misc"], simulate=True)
    assert cmd[-1] == "-simulate"
    assert "-always" not in cmd


def test_interwiki_gets_auto_force():
    cmd = rj.build_cmd(["interwiki", "-quiet"])
    assert cmd[-2:] == ["-auto", "-force"]


def test_interwiki_simulate_takes_precedence():
    cmd = rj.build_cmd(["interwiki", "-quiet"], simulate=True)
    assert cmd[-1] == "-simulate"
    assert "-auto" not in cmd


def test_run_job_raises_on_failure(monkeypatch):
    """子进程非零退出必须抛出，由调用方决定是否继续。"""

    def fake_run(*args, **kwargs):
        raise CalledProcessError(1, ["x"])

    monkeypatch.setattr(rj, "run", fake_run)
    with pytest.raises(CalledProcessError):
        rj.run_job(["touch"])


@pytest.mark.parametrize(
    ("args", "failed_job", "code", "continues"),
    [
        ([], "re0_image", 75, True),
        (["image", "touch"], "re0_image", 75, False),
        (["image"], "re0_image", 75, False),
        (["-s"], "re0_image", 1, True),
        ([], "re0_image", 1, True),
        ([], "touch", 75, True),
        (["image", "touch"], "re0_image", 1, False),
        (["image", "touch", "-s"], "re0_image", 1, False),
        ([], "re0_image", 130, False),
    ],
)
def test_loop_continues_after_failure_but_named_jobs_and_interrupts_stop(
    monkeypatch, caplog, args, failed_job, code, continues
):
    import src.jobs.jobs as schedule
    import src.jobs.run_job as runner

    calls = []
    waits = []

    def run(cmd, simulate):
        calls.append(cmd[0])
        if cmd[0] == failed_job and calls.count(failed_job) == 1:
            raise CalledProcessError(code, cmd)

    def sleep(delay):
        waits.append(delay)
        if len(waits) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(
        schedule, "jobs", [j for j in jobs if j.name in {"image", "touch"}]
    )
    monkeypatch.setattr(runner, "run_job", run)
    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(sys, "argv", ["main.py", *args])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(REPO_ROOT / "main.py"), run_name="__main__")
    if continues:
        assert exc.value.code == 130
        assert calls == ["re0_image", "touch"] * 2
        assert len(waits) == 2 and waits[0] == waits[1] > 0
        if failed_job == "re0_image" and code == 75:
            assert "未完成" in caplog.text and "ERROR" not in caplog.text
        else:
            assert failed_job.removeprefix("re0_") in caplog.text
            assert f"exit {code}" in caplog.text and "ERROR" in caplog.text
    else:
        assert exc.value.code == code
        assert calls == (
            ["re0_image"] if failed_job == "re0_image" else ["re0_image", "touch"]
        )
        assert waits == []


def test_loop_survives_launch_error_and_all_jobs_failing(monkeypatch, caplog):
    import src.jobs.jobs as schedule
    import src.jobs.run_job as runner

    calls = []

    def run(cmd, simulate):
        calls.append(cmd[0])
        if cmd[0] == "re0_nekoquote":
            raise OSError("cannot start")
        raise CalledProcessError(1, cmd)

    def stop(delay):
        assert delay > 0
        raise KeyboardInterrupt

    monkeypatch.setattr(
        schedule, "jobs", [j for j in jobs if j.name in {"nekoquote", "touch"}]
    )
    monkeypatch.setattr(runner, "run_job", run)
    monkeypatch.setattr(time, "sleep", stop)
    monkeypatch.setattr(sys, "argv", ["main.py"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(REPO_ROOT / "main.py"), run_name="__main__")
    assert exc.value.code == 130
    assert calls == ["re0_nekoquote", "touch"]
    assert "nekoquote" in caplog.text and "touch" in caplog.text


@pytest.fixture
def writer_available(isolated_write_lock):
    from concurrent.futures import ThreadPoolExecutor

    from filelock import FileLock, Timeout

    def other_writer():
        try:
            with FileLock(isolated_write_lock, timeout=0):
                return True
        except Timeout:
            return False

    with ThreadPoolExecutor(max_workers=1) as thread:
        yield lambda: thread.submit(other_writer).result(timeout=5)


@pytest.mark.parametrize("simulate", [False, True])
def test_formal_job_excludes_writers_and_releases_on_error(
    monkeypatch, simulate, writer_available
):
    from src.reports import errors

    results = []

    def record(name, code, detail):
        results.append((name, code, writer_available()))

    def fail(*args, **kwargs):
        assert writer_available() is simulate
        raise CalledProcessError(17, args[0])

    monkeypatch.setattr(errors, "record", record)
    monkeypatch.setattr(rj, "run", fail)
    with pytest.raises(CalledProcessError) as exc:
        rj.run_job(["re0_tab_sync"], simulate)
    assert exc.value.returncode == 17
    assert results == ([] if simulate else [("tab-sync", 17, False)])
    assert writer_available()


@pytest.mark.parametrize("mode", ["publish", "republish", "skip", "auto-skip"])
def test_llm_and_jobs_share_a_writer_lock(
    tmp_path, monkeypatch, writer_available, mode
):
    from test_llm_publish import META, SLUG, FakeWiki, lt, make_work

    work = make_work(tmp_path, monkeypatch)
    new = work / f"{SLUG}.new.txt"
    new.write_text("{{Init}}\n新文。", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, strict_base=True)
    observed = []
    wiki.before_save = lambda: observed.append(writer_available())
    wiki.after_save = lambda: observed.append(writer_available())
    if mode == "skip":
        lt.cmd_skip(SLUG, "无需更新")
    elif mode == "auto-skip":
        lt.evaluate_candidate({"title": META["title"], "cold": META["cold"]})
    else:
        lt.cmd_publish(SLUG)
        if mode == "republish":
            new.write_text("{{Init}}\n修订文。", encoding="utf-8")
            lt.cmd_republish(SLUG)
    assert observed == [False, False] * (2 if mode == "republish" else 1)
    assert writer_available()
