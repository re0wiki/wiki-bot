"""正式任务子进程：标准 pwb 装载器 + 独占本次全量扫描的问题清单。"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / "pwb"), str(ROOT)]

import pywikibot as pwb
from pywikibot import maintenance
from src import reports
from src.jobs.jobs import jobs
from src.jobs.run_job import build_cmd


def run_script(argv: list[str]) -> None:
    from pywikibot.scripts import wrapper

    script, *args = argv
    folder = "src" if script.startswith("re0_") else "pwb"
    wrapper.run_python_file(str(ROOT / folder / "scripts" / f"{script}.py"), args)


def main(argv: list[str]) -> None:
    # 禁止 -page、-limit、-restore 或临时参数把残缺样本当成完整快照。
    matches = [
        j.name for j in jobs if j.name in reports.JOBS and build_cmd(j.cmd)[2:] == argv
    ]
    if len(matches) != 1:
        raise SystemExit("只接受 main.py 已登记的完整正式任务参数")
    job = matches[0]
    review = None
    if job.startswith("fix:"):
        from src.reports.cleanup import REVIEWERS

        review = REVIEWERS[job]
    with maintenance.capture(review=review) as batch:
        try:
            run_script(argv)
        except Exception, SystemExit:
            # move/image/nekoquote 可在完整核对后汇总单项失败。报告不能吃掉原退出码。
            if batch.completed:
                try:
                    reports.submit(job, batch)
                except Exception:  # noqa: BLE001 - 优先传播任务本身的错误
                    pwb.exception("更新失败项报告时出错，保留原任务失败")
            raise
    reports.submit(job, batch)


if __name__ == "__main__":
    main(sys.argv[1:])
