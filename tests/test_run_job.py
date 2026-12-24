"""src/jobs/run_job.py 命令行拼装的纯函数测试（不触 wiki、不起子进程）。"""

import sys
from subprocess import CalledProcessError

import pytest
from repo_loader import load_module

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
    """子进程非零退出必须抛出——不吞失败（吞了循环模式会故障期空转锤站）。"""

    def fake_run(*args, **kwargs):
        raise CalledProcessError(1, ["x"])

    monkeypatch.setattr(rj, "run", fake_run)
    with pytest.raises(CalledProcessError):
        rj.run_job(["touch"])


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
    def fail(*args, **kwargs):
        assert writer_available() is simulate
        raise CalledProcessError(17, args[0])

    monkeypatch.setattr(rj, "run", fail)
    with pytest.raises(CalledProcessError) as exc:
        rj.run_job(["re0_tab_sync"], simulate)
    assert exc.value.returncode == 17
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
