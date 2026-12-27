import logging
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from subprocess import CalledProcessError, run
from tempfile import TemporaryDirectory

from src.jobs import ERROR_FILE, IMAGE_CDN_CHALLENGE, INTERRUPTED
from src.jobs.jobs import jobs
from src.wiki_write import wiki_write_lock

logger = logging.getLogger(__name__)

# 强制子进程 stdio 用 UTF-8：比 mbcs（系统 ANSI 代码页，仅在 zh-CN 机器上
# 恰好是 GBK）确定，不依赖区域设置。capture_output=False（循环模式）时子进程
# 继承控制台，走 WriteConsoleW 宽字符 API，不受此变量影响，显示行为不变。
CHILD_ENV = os.environ | {"PYTHONIOENCODING": "utf-8"}


def _job_name(cmd: list[str]) -> str | None:
    return next((j.name for j in jobs if j.cmd == cmd), None)


def build_cmd(job: list[str], simulate: bool = False) -> list[str]:
    """拼 pwb.py 命令行。

    解释器用 sys.executable 而非裸 "python"：后者从 PATH 解析，在 venv 未
    激活的 shell 里可能是没有项目依赖（opencc 等）的其他 Python 版本。
    """
    scheduled = not simulate and _job_name(job) is not None
    entry = "src/jobs/report_job.py" if scheduled else "pwb/pwb.py"
    cmd = [sys.executable, entry, *job]
    if simulate:
        cmd.append("-simulate")
    elif job[0] == "interwiki":
        cmd.append("-auto")
        cmd.append("-force")
    else:
        cmd.append("-always")
    return cmd


def _record_result(name: str, code: int | None, path: Path) -> None:
    """报告故障不能吞掉原始退出码，也不能把成功的写入误判为需要重跑。"""
    try:
        from src.reports.errors import record

        detail = path.read_text(encoding="utf-8") if code and path.exists() else ""
        record(name, code, detail)
    except Exception, SystemExit:
        logger.exception("更新 %s 的任务失败报告时出错", name)


@contextmanager
def _track_job(job: list[str], simulate: bool):
    if simulate:
        yield CHILD_ENV
        return
    # 从子进程预载到父进程更新失败报告，都与同一检出的其他写入互斥。
    with wiki_write_lock():
        name = _job_name(job)
        if name is None:
            yield CHILD_ENV
            return
        with TemporaryDirectory() as folder:
            path = Path(folder) / "error"
            try:
                yield CHILD_ENV | {ERROR_FILE: str(path)}
            except CalledProcessError as exc:
                if exc.returncode not in INTERRUPTED and not (
                    name == "image" and exc.returncode == IMAGE_CDN_CHALLENGE
                ):
                    _record_result(name, exc.returncode, path)
                raise
            except OSError:
                _record_result(name, None, path)
                raise
            else:
                _record_result(name, 0, path)


def run_job(job: list[str], simulate=False, capture_output=False) -> str | None:
    """非零退出抛 CalledProcessError，由调度器决定是否继续。"""
    cmd = build_cmd(job, simulate)

    # 保持任务日志首尾命令一致；调度器自身的报告读写不计入子任务日志。
    with _track_job(job, simulate) as env:
        logger.info("=" * 16 + "start" + "=" * 16)
        logger.info(cmd)
        try:
            res = run(
                cmd,
                capture_output=capture_output,
                env=env,
                encoding="utf-8",
                errors="replace",
                check=True,
            )
        finally:
            logger.info(cmd)
            logger.info("=" * 16 + "end" + "=" * 16)
    return res.stdout
